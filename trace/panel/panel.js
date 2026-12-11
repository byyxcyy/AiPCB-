'use strict';

/* trace 面板
 *
 * 纪律（与 ADR-001/ADR-020 一致）：
 * - 只读 + 发意图：这里没有任何写画布的代码，也没有 eda.* 调用；
 * - 计算全在服务端：本文件只做请求、渲染与交互；
 * - 服务端回的每个数都带来源；前端不"补算"任何物理量。
 */

(() => {
  const $ = (id) => document.getElementById(id);

  const els = {
    ver: $('ver'), connDot: $('conn-dot'), connText: $('conn-text'),
    fidelity: $('fidelity'), latency: $('latency'),
    formRc: $('form-rc'), formDivider: $('form-divider'), formSk: $('form-sk'),
    fc: $('fc'), rs: $('rs'), rl: $('rl'), rPart: $('r-part'), cPart: $('c-part'),
    biasV: $('bias-v'), temp: $('temp'), mc: $('mc'), dist: $('dist'),
    vin: $('vin'), vout: $('vout'), dRl: $('d-rl'), iMa: $('i-ma'),
    r1Part: $('r1-part'), r2Part: $('r2-part'),
    skFc: $('sk-fc'), skQ: $('sk-q'), skRs: $('sk-rs'), skRl: $('sk-rl'),
    skVoutPk: $('sk-vout-pk'), skR1: $('sk-r1-part'), skR2: $('sk-r2-part'),
    skC1: $('sk-c1-part'), skC2: $('sk-c2-part'), skOpamp: $('sk-opamp-part'),
    skMc: $('sk-mc'), skDist: $('sk-dist'),
    formLdo: $('form-ldo'), ldoVin: $('ldo-vin'), ldoIout: $('ldo-iout'),
    ldoTa: $('ldo-ta'), ldoPart: $('ldo-part'), ldoCout: $('ldo-cout'),
    ldoCin: $('ldo-cin'), ldoCbyp: $('ldo-cbyp'), ldoEn: $('ldo-en'),
    ldoEsrFreq: $('ldo-esr-freq'),
    hint: $('input-hint'), solution: $('solution'), solutionSub: $('solution-sub'),
    chartTitle: $('chart-title'), chart: $('chart'), tooltip: $('tooltip'),
    banner: $('banner'), stats: $('chart-stats'), xcheckBtn: $('xcheck'),
    xcheckOut: $('xcheck-out'),
    marginCount: $('margin-count'), marginHeadline: $('margin-headline'),
    margins: $('margins'), cands: $('cands'), candNote: $('cand-note'),
    prov: $('prov'), uncovered: $('uncovered'), reset: $('reset'),
    tabs: Array.from(document.querySelectorAll('.tab')),
  };

  const TOKEN = new URLSearchParams(location.search).get('token') || '';
  // 两种托管方式共用同一份前端：
  // - 浏览器直接开 http://127.0.0.1:8765/panel/：同源，BASE 就是 location.origin；
  // - 被 .eext 内嵌（扩展页是 blob，同源但跨源到服务）：入口注入 __TRACE_BASE__。
  const SERVICE_BASE = String(window.__TRACE_BASE__ || window.__EDA_DESIGN_BASE__
    || location.origin).replace(/\/+$/, '');
  const api = (path) => SERVICE_BASE + path;
  const AUTH = TOKEN ? { Authorization: `Bearer ${TOKEN}` } : {};
  const DEBOUNCE_MS = 180;
  const DEFAULTS = {
    rc_lpf: {
      fc: '1.45k', rs: '100', rl: '1M', r_part: 'C21190', c_part: 'C1591',
      bias_v: '', temp: '', mc: 200, dist: 'auto',
    },
    divider: {
      vin: '5', vout: '3.4', rl: '1M', i_ma: '1', r1_part: 'C23162', r2_part: 'C25804',
    },
    sallen_key: {
      fc: '1k', q: '0.707', rs: '100', rl: '1M', vout_pk: '1',
      r1_part: 'C23008', r2_part: 'C23008', c1_part: 'C84723', c2_part: 'C1613',
      opamp_part: 'C398358', mc: 200, dist: 'auto',
    },
    ldo_stability: {
      vin: '5', iout: '0.5', ta: '25', part: 'C2867572',
      cout_part: 'C15850', cin_part: 'C15849', cbyp_part: 'C1525',
      en_mode: 'vin', esr_freq: '',
    },
  };

  const TOPOS = ['rc_lpf', 'divider', 'sallen_key', 'ldo_stability'];

  let topo = TOPOS.includes(new URLSearchParams(location.search).get('topo'))
    ? new URLSearchParams(location.search).get('topo') : 'rc_lpf';
  let ws = null;
  let connected = false;
  let retry = 0;
  let reqSeq = 0;
  let latestReq = 0;
  let sentAt = 0;
  let lastState = null;
  let catalog = [];
  let opamps = [];
  let ldos = [];
  let hover = -1;
  let xcheckBusy = false;
  let timer = null;

  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  };
  const setText = (node, text) => { node.textContent = text == null ? '' : String(text); };
  const fmtMs = (v) => (v == null ? '—' : `${v.toFixed(v < 10 ? 2 : 1)} ms`);
  const pct = (v) => `${(v * 100).toFixed(1)}%`;

  // ---------------------------------------------------------------- 连接

  function wsUrl() {
    const proto = SERVICE_BASE.startsWith('https:') ? 'wss' : 'ws';
    const host = SERVICE_BASE.replace(/^https?:\/\//, '');
    const q = TOKEN ? `?token=${encodeURIComponent(TOKEN)}` : '';
    return `${proto}://${host}/ws${q}`;
  }

  function connect() {
    setConn('connecting');
    try {
      ws = new WebSocket(wsUrl());
    } catch (err) {
      scheduleReconnect();
      return;
    }
    ws.onopen = () => {
      connected = true;
      retry = 0;
      setConn('ok');
      ws.send(JSON.stringify({ type: 'hello' }));
      requestUpdate(true);
    };
    ws.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      if (msg.type === 'state') onState(msg);
      else if (msg.type === 'error') showBanner(msg.error || '服务端错误', 'warn');
      else if (msg.type === 'hello') {
        if (msg.version) setText(els.ver, `v${msg.version}`);
      }
    };
    ws.onclose = () => {
      connected = false;
      setConn('bad');
      scheduleReconnect();
    };
    ws.onerror = () => { try { ws.close(); } catch { /* ignore */ } };
  }

  function scheduleReconnect() {
    retry += 1;
    setTimeout(connect, Math.min(500 * retry, 4000));
  }

  function setConn(kind) {
    els.connDot.className = 'dot' + (kind === 'ok' ? ' ok' : kind === 'bad' ? ' bad' : '');
    setText(els.connText,
      kind === 'ok' ? '已连接' : kind === 'bad' ? '连接断开，重试中…' : '连接中…');
  }

  // ---------------------------------------------------------------- 请求

  function readForm() {
    if (topo === 'rc_lpf') {
      const p = {
        topo, fc: els.fc.value.trim(), rs: els.rs.value.trim(), rl: els.rl.value.trim(),
        r_part: els.rPart.value || null, c_part: els.cPart.value || null,
        mc: Number(els.mc.value) || 200, dist: els.dist.value,
      };
      if (els.biasV.value.trim() !== '') p.bias_v = Number(els.biasV.value);
      if (els.temp.value.trim() !== '') p.temp = Number(els.temp.value);
      return p;
    }
    if (topo === 'ldo_stability') {
      const p = {
        topo, vin: els.ldoVin.value.trim(), iout: els.ldoIout.value.trim(),
        ta: els.ldoTa.value.trim(),
        part: els.ldoPart.value || null,
        cout_part: els.ldoCout.value || null,
        cin_part: els.ldoCin.value || null,
        cbyp_part: els.ldoCbyp.value || null,
        en_mode: els.ldoEn ? (els.ldoEn.value || 'vin') : 'vin',
      };
      const f = els.ldoEsrFreq.value.trim();
      if (f !== '') p.esr_freq = f;   // 空 = 默认 100k（报告里标为工程假设）
      return p;
    }
    if (topo === 'ldo_stability' && cand.role === 'COUT') els.ldoCout.value = cand.lcsc;
    if (topo === 'sallen_key') {
      return {
        topo, fc: els.skFc.value.trim(), q: els.skQ.value.trim(),
        rs: els.skRs.value.trim(), rl: els.skRl.value.trim(),
        vout_pk: els.skVoutPk.value.trim(),
        r1_part: els.skR1.value || null, r2_part: els.skR2.value || null,
        c1_part: els.skC1.value || null, c2_part: els.skC2.value || null,
        opamp_part: els.skOpamp.value || null,
        mc: Number(els.skMc.value) || 200, dist: els.skDist.value,
      };
    }
    return {
      topo, vin: els.vin.value.trim(), vout: els.vout.value.trim(),
      rl: els.dRl.value.trim(), i_ma: els.iMa.value.trim(),
      r1_part: els.r1Part.value || null, r2_part: els.r2Part.value || null,
    };
  }

  function scheduleUpdate() {
    clearTimeout(timer);
    timer = setTimeout(() => requestUpdate(false), DEBOUNCE_MS);
  }

  function requestUpdate(immediate) {
    if (!connected || !ws || ws.readyState !== WebSocket.OPEN) {
      if (immediate) setTimeout(() => requestUpdate(true), 200);
      return;
    }
    clearTimeout(timer);
    reqSeq += 1;
    latestReq = reqSeq;
    sentAt = performance.now();
    clearXcheck();
    ws.send(JSON.stringify({ type: 'update', id: reqSeq, payload: readForm() }));
  }

  function onState(msg) {
    if (!msg.id || msg.id !== latestReq) return;   // 丢弃过期回包（快速输入时会有）
    const roundtrip = performance.now() - sentAt;
    setText(els.latency, fmtMs(roundtrip));
    els.latency.title = `往返 ${roundtrip.toFixed(1)} ms；服务端计算 ` +
      `${msg.state?.timing?.total_ms ?? '?'} ms`;
    lastState = msg.state;
    render(msg.state);
  }

  // ---------------------------------------------------------------- 渲染

  function render(s) {
    if (!s || s.ok === false) {
      showBanner((s && s.error) || '服务端返回了错误', 'warn');
      return;
    }
    hideBanner();
    if (!catalog.length && s.params_catalog) {
      catalog = s.params_catalog;
      fillAllSelects(s);
    }
    if (!ldos.length && s.ldo_catalog && s.ldo_catalog.length) {
      ldos = s.ldo_catalog;
      fillLdoSelect(els.ldoPart, s.inputs?.part || els.ldoPart.value);
    }
    setText(els.ver, `v${s.version}`);
    els.fidelity.textContent = s.fidelity || 'analytic';
    els.fidelity.className = 'pill' + (s.fidelity === 'spice' ? ' spice' : '');

    const infeasible = s.result?.feasibility === 'infeasible';
    if (infeasible) {
      showBanner(`无解：${(s.result.errors || []).join('；')}`, 'warn');
    } else {
      hideBanner();
    }

    renderSolution(s);
    renderMargins(s);
    renderCandidates(s);
    renderProvenance(s);
    renderUncovered(s);
    renderHint(s);
    renderChart(s);
    renderStats(s);
  }

  function renderSolution(s) {
    const r = s.result;
    if (!r) { setText(els.solution, '—'); return; }
    if (r.feasibility === 'infeasible') {
      setText(els.solution, '无解');
      setText(els.solutionSub, (r.errors || [])[0] || '');
      return;
    }
    if (s.topology.id === 'rc_lpf') {
      setText(els.solution, `R ${r.R_human} · C ${r.C_human} → fc ${fmtHz(r.fc_actual_hz)}`);
      const extra = s.operating_point?.bias
        ? `偏压 ${s.operating_point.bias.voltage_v}V：C 有效 ${r.C_eff_human}`
        : `直流增益 ${r.dc_gain.toFixed(4)}`;
      setText(els.solutionSub, extra);
    } else if (s.topology.id === 'sallen_key') {
      const sameR = Math.abs(r.R1 - r.R2) <= 1e-9 * Math.abs(r.R1);
      const rtxt = sameR ? `R1=R2 ${r.R1_human}`
        : `R1 ${r.R1_human} · R2 ${r.R2_human}`;
      setText(els.solution,
        `${rtxt} · C1 ${r.C1_human} · C2 ${r.C2_human} → fc ${fmtHz(r.fc_actual_hz)} · Q ${r.q_actual.toFixed(3)}`);
      const gbw = (r.opamp?.rows || []).find((x) => x.name === 'GBW');
      const sub = [`f0 ${fmtHz(r.f0_hz)}`, `ζ ${r.zeta.toFixed(3)}`];
      if (gbw && gbw.required != null) sub.push(`运放 GBW 要求 ≥ ${fmtHz(gbw.required)}`);
      setText(els.solutionSub, sub.join(' · '));
    } else if (s.topology.id === 'ldo_stability') {
      setText(els.solution,
        `${r.part.mpn} · ${fmtV(r.vout_v)} / ${Number(r.iout_a).toFixed(2)} A → Tj ${Number(r.tj_c).toFixed(1)} ℃`);
      setText(els.solutionSub,
        `Pd ${Number(r.pd_w).toFixed(3)} W · 压差 ${Number(r.headroom_v).toFixed(2)} V · ` +
        (r.esr_ohm != null ? `ESR ${fmtOhm(r.esr_ohm)} @ ${niceHz(r.esr_freq_hz)}` : 'ESR 不可评估'));
    } else {
      setText(els.solution, `R1 ${r.R1_human} · R2 ${r.R2_human} → Vout ${r.vout_actual.toFixed(4)} V`);
      setText(els.solutionSub,
        `分压电流 ${r.i_divider_ma.toFixed(3)} mA · 功耗 ${r.p_divider_mw.toFixed(3)} mW`);
    }
  }

  function renderMargins(s) {
    const items = s.margins || [];
    const sum = s.margin_summary || {};
    els.margins.replaceChildren();
    setText(els.marginCount, items.length ? `${sum.fail || 0} 失败 / ${sum.warn || 0} 警戒` : '—');
    const head = els.marginHeadline;
    head.className = 'headline' + (sum.fail ? ' fail' : sum.warn ? ' warn' : '');
    setText(head, sum.headline || '—');

    for (const m of items) {
      const card = el('div', `margin sev-${m.severity}` +
        (m.kind === 'experience' ? ' expression' : ''));
      const top = el('div', 'margin-top');
      top.append(el('span', 'margin-label', m.label));
      top.append(el('span', 'margin-kind',
        m.kind === 'hard' ? '判据' : m.kind === 'experience' ? '经验' : '信息'));
      card.append(top);
      card.append(el('div', 'margin-display', m.display));
      card.append(el('div', 'margin-limit', `限值 ${m.limit_display}`));
      const bar = el('div', 'bar');
      const fill = el('i');
      const frac = Number.isFinite(m.margin_frac) ? Math.max(0, Math.min(1, m.margin_frac)) : 0;
      fill.style.width = `${(m.margin_frac < 0 ? 1 : frac) * 100}%`;
      bar.append(fill);
      card.append(bar);
      card.append(el('div', 'margin-why', `${m.why}（${m.source}）`));
      els.margins.append(card);
    }
    if (!items.length) els.margins.append(el('div', 'empty', '无可用判据'));
  }

  function renderCandidates(s) {
    const c = s.candidates || { items: [] };
    els.cands.replaceChildren();
    setText(els.candNote, c.price_note || '');
    for (const cand of c.items || []) {
      const btn = el('button', 'cand');
      btn.type = 'button';
      btn.append(el('span', 'cand-role', cand.role));
      const main = el('div', 'cand-main');
      main.append(el('div', 'cand-name', `${cand.value} · ${cand.lcsc}`));
      const bits = [];
      if (cand.tolerance) bits.push(cand.tolerance);
      if (cand.fc_hz) bits.push(`fc ${fmtHz(cand.fc_hz)}`);
      if (cand.q != null) bits.push(`Q ${Number(cand.q).toFixed(3)}`);
      if (cand.vout_v) bits.push(`Vout ${cand.vout_v.toFixed(4)} V`);
      if (cand.esr_ohm != null) bits.push(`ESR ${fmtOhm(cand.esr_ohm)}`);
      if (cand.cout_eff_uf != null) bits.push(`有效 ${Number(cand.cout_eff_uf).toFixed(3)} µF`);
      if (cand.voltage_rating != null) bits.push(`额定 ${cand.voltage_rating} V`);
      if (cand.fc_err_pct != null && cand.q_err_pct != null) {
        bits.push(`fc 偏 ${cand.fc_err_pct.toFixed(2)}% · Q 偏 ${cand.q_err_pct.toFixed(2)}%`);
      } else if (cand.notes && cand.notes.length) {
        bits.push(cand.notes[0]);
      }
      main.append(el('div', 'cand-sub', bits.join(' · ')));
      btn.append(main);
      const err = el('div', 'cand-err');
      if (cand.delta_err_pp != null && cand.err_pct != null) {
        const delta = cand.delta_err_pp;
        err.append(el('div', `cand-${cand.verdict}`,
          `${delta > 0 ? '+' : ''}${delta.toFixed(2)} pp`));
        err.append(el('div', 'fine',
          `${cand.err_pct.toFixed(2)}% ${cand.q != null ? '最大偏差' : '偏差'}`));
      } else if (cand.margin_frac != null) {
        // LDO 的候选按"距窗口边界多远"排：margin_frac 是窗口两侧中较近的一侧
        err.append(el('div', `cand-${cand.margin_frac > 0.2 ? 'better' : 'worse'}`,
          `${(cand.margin_frac * 100).toFixed(0)}%`));
        err.append(el('div', 'fine', '距窗口边界'));
      }
      btn.append(err);
      btn.addEventListener('click', () => applyCandidate(cand));
      els.cands.append(btn);
    }
    if (!(c.items || []).length) {
      els.cands.append(el('div', 'empty', c.note || '没有候选'));
    }
    for (const x of c.excluded || []) {
      const p = el('p', 'fine', `${x.lcsc || ''} ${x.mpn || ''} 未列入：${x.reason}`);
      els.cands.append(p);
    }
    if (c.opamp_note) els.cands.append(el('p', 'fine', c.opamp_note));
  }

  function applyCandidate(cand) {
    if (topo === 'rc_lpf' && cand.role === 'C') els.cPart.value = cand.lcsc;
    if (topo === 'rc_lpf' && cand.role === 'R') els.rPart.value = cand.lcsc;
    if (topo === 'divider' && cand.role === 'R1') els.r1Part.value = cand.lcsc;
    if (topo === 'divider' && cand.role === 'R2') els.r2Part.value = cand.lcsc;
    if (topo === 'sallen_key') {
      const sel = { R1: els.skR1, R2: els.skR2, C1: els.skC1, C2: els.skC2,
        U: els.skOpamp }[cand.role];
      if (sel) sel.value = cand.lcsc;
    }
    requestUpdate(true);
  }

  function renderProvenance(s) {
    const p = s.provenance || {};
    els.prov.replaceChildren();
    for (const part of p.parts || []) {
      const card = el('div', 'part');
      const head = el('div', 'part-head');
      head.append(el('span', 'part-role', part.role || '—'));
      head.append(el('span', 'part-name', part.value || '—'));
      head.append(el('span', 'part-mpn', part.mpn || ''));
      card.append(head);

      const dl = el('dl', 'kv');
      if (part.kind === 'opamp') {
        // 运放没有 Value/容差：溯源给的是库身份、引脚映射与库规格（ADR-026）
        addKv(dl, '型号', part.mpn);
        addKv(dl, '封装', part.package);
        const pins = part.pins || {};
        addKv(dl, '引脚映射',
          `OUT=${pins.out} · IN+=${pins.in_plus} · IN−=${pins.in_minus} · ` +
          `V+=${pins.vcc} · V−=${pins.gnd}`);
        const sp = part.specs || {};
        addKv(dl, '库规格',
          `GBW ${fmtHz(sp.gbw_hz)} · SR ${(sp.sr_v_per_s / 1e6).toFixed(1)} V/µs · ` +
          `Iout ${(sp.iout_a * 1e3).toFixed(0)} mA`);
        addKv(dl, '库身份', `${part.libraryUuid} / ${part.uuid}`);
        if (part.datasheet_url) {
          const pages = (part.datasheet_pages || []);
          addKvLink(dl, '手册', pages.length ? `p.${pages.join(',')}` : 'PDF',
            part.datasheet_url);
        }
        addKv(dl, '来源', part.source || '未注明');
        addKv(dl, '取数', part.fetched_at || '未注明');
        card.append(dl);
        els.prov.append(card);
        continue;
      }
      if (part.kind === 'ldo') {
        // LDO 不在参数表里：溯源给的是芯片库条目（引脚全归属 + 手册窗口 + θJA）
        const pins = part.pins || {};
        const names = part.pinNames || {};
        const pinTxt = Object.keys(pins).sort().map((role) => {
          const nums = pins[role];
          const label = { vin: 'IN', vout: 'OUT', gnd: 'GND', en: 'EN',
            sns: 'SNS', ep: 'EP' }[role] || role;
          return `${label}=${nums.map((n) => names[n] ? `${n}(${names[n]})` : n).join('+')}`;
        }).join(' · ');
        addKv(dl, '封装', part.package);
        addKv(dl, '规格', `${Number(part.vout_v).toFixed(2)} V / ${part.iout_max_a} A`);
        addKv(dl, '引脚归属', pinTxt || '—');
        const straps = part.requiredStraps || {};
        const defaults = part.defaultStraps || {};
        const strapTxt = [
          ...Object.entries(straps).map(([a, b]) => `${a}→${b}（手册要求）`),
          ...Object.entries(defaults).map(([a, b]) => `${a}→${b}（设计默认）`),
        ].join(' · ');
        if (strapTxt) addKv(dl, '强制连接', strapTxt);
        addKv(dl, '热阻', `θJA ${part.theta_ja_c_per_w} ℃/W · Tj_max ${part.tj_max_c} ℃`);
        if (part.theta_ja_conditions) addKv(dl, '热阻条件', part.theta_ja_conditions);
        const win = part.esr_window_ohm;
        addKv(dl, 'ESR 窗口',
          win ? `${fmtOhm(win[0])} – ${fmtOhm(win[1])}` : '手册未给（稳定性不可评估）');
        if (part.stability_condition) addKv(dl, '窗口条件', part.stability_condition);
        const ps = part.pinSource || {};
        if (ps.pinFingerprint) {
          addKv(dl, '引脚指纹', String(ps.pinFingerprint).slice(0, 16) + '…（脚号+名字）');
        }
        addKv(dl, '库身份', `${part.libraryUuid} / ${part.uuid}`);
        if (part.datasheet_url) {
          const pages = (part.datasheet_pages || []);
          addKvLink(dl, '手册', pages.length ? `p.${pages.join(',')}` : 'PDF',
            part.datasheet_url);
        }
        addKv(dl, '来源', part.source || '未注明');
        addKv(dl, '取数', part.fetched_at || '未注明');
        card.append(dl);
        els.prov.append(card);
        continue;
      }
      addKv(dl, 'LCSC', part.lcsc);
      addKv(dl, '容差', part.tolerance
        ? `${part.tolerance}（${pct(part.tolerance_frac)}）`
        : '未知：不参与容差分析');
      if (part.conditions) {
        const cond = ['package', 'dielectric', 'voltage_rating']
          .filter((k) => part.conditions[k])
          .map((k) => part.conditions[k]).join(' / ');
        if (cond) addKv(dl, '条件', cond);
      }
      if (part.tolerance_dist) {
        const d = part.tolerance_dist;
        addKv(dl, '分布', d.kind === 'normal'
          ? `正态（规格限 = ${d.sigmas_at_limit || 3}σ，截断）· 假设`
          : `均匀（仅知限值）· 假设`);
        addKv(dl, '依据', d.source || '未注明');
      }
      if (part.datasheet_url && (part.datasheet_pages || []).length) {
        addKvLink(dl, '手册', `p.${part.datasheet_pages.join(',')}`, part.datasheet_url);
      } else if (part.datasheet_url) {
        addKvLink(dl, '手册', 'PDF', part.datasheet_url);
      } else {
        addKv(dl, '手册', '无页码（见来源说明）');
      }
      if (part.kind === 'capacitor') {
        if (part.has_dc_bias) {
          addKv(dl, '偏压曲线', `${part.dc_bias_conditions} · ${part.dc_bias_range?.[1]}V 以内`);
        } else {
          addKv(dl, '偏压曲线', '未采集（不可评估）');
        }
      }
      addKv(dl, '来源', part.source || '未注明');
      addKv(dl, '取数', part.fetched_at || '未注明');
      card.append(dl);
      els.prov.append(card);
    }

    if ((p.formulas || []).length) {
      const box = el('div', 'formulas');
      for (const f of p.formulas) {
        const row = el('div', 'formula');
        row.append(el('code', '', f.expr));
        row.append(document.createTextNode(` = ${f.substituted} → ${f.value}`));
        box.append(row);
      }
      els.prov.append(box);
    }
    if ((p.assumptions || []).length) {
      const box = el('div', 'formulas');
      box.append(el('div', 'formula', `适用假设：${p.assumptions.join('、')}`));
      els.prov.append(box);
    }
  }

  function addKv(dl, key, value) {
    dl.append(el('dt', '', key));
    dl.append(el('dd', '', value));
  }

  function addKvLink(dl, key, text, href) {
    dl.append(el('dt', '', key));
    const dd = el('dd');
    const a = el('a', '', text);
    a.href = href;
    a.target = '_blank';
    a.rel = 'noreferrer';
    dd.append(a);
    dl.append(dd);
  }

  function renderUncovered(s) {
    els.uncovered.replaceChildren();
    const box = el('div');
    box.append(el('div', 'fine', `有效域：${(s.topology.validity?.rules || []).join('；') || '未声明'}`));
    const ul = el('ul');
    for (const item of s.uncovered || []) ul.append(el('li', '', item));
    box.append(ul);
    if ((s.provenance?.decisions || []).length) {
      box.append(el('div', 'fine', '相关决策：' +
        s.provenance.decisions.map((d) => `${d.id} ${d.note}`).join('；')));
    }
    els.uncovered.append(box);
  }

  function renderHint(s) {
    if (topo === 'ldo_stability') {
      const r = s.result || {};
      const notes = [];
      if (r.stability === 'not_evaluated') {
        notes.push(`稳定性不可评估：${r.esr_note || '缺窗口/缺 ESR 数据'}（unknown ≠ 通过）`);
      }
      if (r.esr_freq_assumed) {
        notes.push('ESR 频点是默认 100kHz（工程假设）——手册通常不给测试频率，频点变了结论可能翻转');
      }
      if (!r.cout_uf) notes.push('未绑定输出电容：容值与 ESR 窗口都无法判定');
      if (!r.cin_part) notes.push('未绑定输入电容 CIN：能判定但不满足落图前提（判据的输入 ≠ 设计的输入）');
      setText(els.hint, notes.join('；'));
      return;
    }
    if (topo === 'sallen_key') {
      const r = s.result || {};
      const notes = [];
      if (!r.opamp_part) {
        notes.push('未绑定运放：requirements 只给要求，选货时要逐条核对手册值');
      } else {
        notes.push('运放只到 requirements（GBW/SR/Iout）：非理想性不进仿真（ADR-024）');
      }
      if (r.C2 > 0 && r.C1 / r.C2 > 100) {
        notes.push('C1/C2 > 100：Q 对容差与寄生过于敏感，量产不建议');
      }
      setText(els.hint, notes.join('；'));
      return;
    }
    const bias = s.inputs?.bias_v;
    if (topo !== 'rc_lpf' || bias == null || !catalog.length) {
      setText(els.hint, '');
      return;
    }
    const cap = catalog.find((p) => p.lcsc === els.cPart.value);
    if (cap && !cap.has_dc_bias) {
      const alts = catalog.filter((p) => p.kind === 'capacitor' && p.has_dc_bias)
        .slice(0, 4).map((p) => p.lcsc).join(' / ');
      setText(els.hint, `${cap.lcsc} 无偏压曲线：偏压评估会报错（不会退化成 1.0）。有曲线的料：${alts}`);
    } else {
      setText(els.hint, '');
    }
  }

  function renderStats(s) {
    els.stats.replaceChildren();
    if (!s.result || s.result.feasibility === 'infeasible') return;
    const r = s.result;
    if (s.topology.id === 'rc_lpf') {
      addStat('fc', fmtHz(r.fc_actual_hz));
      addStat('H0', Number(r.dc_gain).toFixed(5));
      if (s.mc) addStat('MC p5–p95', `${fmtHz(s.mc.fc_p05_hz)}–${fmtHz(s.mc.fc_p95_hz)}`, pct(s.mc.spread_pct / 100));
      if (s.operating_point?.bias) addStat('C 有效', r.C_eff_human);
    } else if (s.topology.id === 'sallen_key') {
      addStat('fc', fmtHz(r.fc_actual_hz));
      addStat('Q', Number(r.q_actual).toFixed(3));
      addStat('f0', fmtHz(r.f0_hz));
      if (s.mc) {
        addStat('MC fc p5–p95',
          `${fmtHz(s.mc.fc_p05_hz)}–${fmtHz(s.mc.fc_p95_hz)}`, pct(s.mc.spread_pct / 100));
        if (s.mc.q_p05 != null) {
          addStat('MC Q p5–p95',
            `${Number(s.mc.q_p05).toFixed(3)}–${Number(s.mc.q_p95).toFixed(3)}`,
            pct(s.mc.q_spread_pct / 100));
        }
      }
    } else if (s.topology.id === 'ldo_stability') {
      addStat('Tj', `${Number(r.tj_c).toFixed(1)} ℃ / ${r.tj_max_c} ℃`);
      addStat('Pd', `${Number(r.pd_w).toFixed(3)} W`);
      addStat('headroom', `${Number(r.headroom_v).toFixed(2)} V`);
      addStat('Cout 有效', r.cout_eff_uf != null ? `${Number(r.cout_eff_uf).toFixed(3)} µF` : '—');
      addStat('ESR@f', r.esr_ohm != null ? fmtOhm(r.esr_ohm) : '不可评估');
      if (s.esr_curve?.band) {
        addStat('频段最低', `${fmtOhm(s.esr_curve.band.min_ohm)} @ ${niceHz(s.esr_curve.band.min_at_hz)}`,
          '（频段是假设）');
      }
    } else {
      addStat('Vout', `${r.vout_actual.toFixed(4)} V`);
      addStat('偏差', `${r.vout_error_pct.toFixed(2)}%`);
      addStat('电流', `${r.i_divider_ma.toFixed(3)} mA`);
      addStat('功耗', `${r.p_divider_mw.toFixed(2)} mW`);
    }
    addStat('服务端计算', `${(s.timing?.total_ms ?? 0).toFixed(1)} ms`);
  }

  function addStat(label, value, extra) {
    const span = el('span');
    span.append(document.createTextNode(`${label} `));
    span.append(el('b', '', value));
    if (extra) span.append(document.createTextNode(` ${extra}`));
    els.stats.append(span);
  }

  // ---------------------------------------------------------------- 画图

  function fitCanvas() {
    const box = els.chart.parentElement.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(200, Math.floor(box.width));
    const h = Math.max(160, Math.floor(box.height));
    els.chart.width = Math.round(w * dpr);
    els.chart.height = Math.round(h * dpr);
    els.chart.style.width = `${w}px`;
    els.chart.style.height = `${h}px`;
    const ctx = els.chart.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w, h };
  }

  function renderChart(s) {
    if (s.topology.id === 'ldo_stability' && s.result && s.esr_curve) {
      drawLdo(s);
      return;
    }
    if (!s.result || s.result.feasibility === 'infeasible' || !s.sweep) {
      clearChart();
      if (s.topology.id === 'divider') drawDivider(s);
      return;
    }
    drawSweep(s);
  }

  function clearChart() {
    const { ctx, w, h } = fitCanvas();
    ctx.clearRect(0, 0, w, h);
  }

  function fmtHz(v) { return niceHz(v); }

  function fmtOhm(v) {
    if (v == null || !Number.isFinite(v)) return '—';
    if (v >= 1) return `${v.toFixed(3)} Ω`;
    if (v >= 1e-3) return `${(v * 1e3).toFixed(v >= 1e-2 ? 2 : 3)} mΩ`;
    return `${(v * 1e6).toFixed(1)} µΩ`;
  }

  function fmtV(v) { return `${Number(v).toFixed(2)} V`; }

  function niceHz(v) {
    if (!Number.isFinite(v)) return '—';
    if (v >= 1e6) return `${(v / 1e6).toFixed(v >= 1e7 ? 0 : 2)} MHz`;
    if (v >= 1e3) return `${(v / 1e3).toFixed(v >= 1e4 ? 0 : 2)} kHz`;
    return `${v.toFixed(v >= 100 ? 0 : 1)} Hz`;
  }

  function drawSweep(s) {
    const { ctx, w, h } = fitCanvas();
    ctx.clearRect(0, 0, w, h);
    const sw = s.sweep;
    const f = sw.f_hz;
    if (!f || !f.length) return;

    const L = 46, R = 14, T = 12, B = 28;
    const gap = 18;
    const magH = (h - T - B - gap) * 0.72;
    const phaseH = (h - T - B - gap) - magH;
    const plotW = w - L - R;

    let lo = Math.min(...sw.band_min_db, ...sw.mag_db);
    lo = Math.max(-90, Math.floor(lo / 10) * 10);
    // SK 的 Q>2 时通带峰值会超过 +5 dB：y 轴上限跟着最高点走，不能把峰裁掉
    const topDb = Math.max(...sw.mag_db, ...sw.band_max_db, 0);
    const hi = Math.max(5, Math.ceil(topDb / 5) * 5);
    const f0 = f[0], f1 = f[f.length - 1];
    const lx0 = Math.log10(f0), lx1 = Math.log10(f1);

    const px = (fv) => L + (Math.log10(fv) - lx0) / (lx1 - lx0) * plotW;
    const pyMag = (db) => T + (hi - db) / (hi - lo) * magH;
    const phaseTop = T + magH + gap;
    // 二阶低通相位走 0…−180°；一阶是 0…−90°。用固定 −90° 会把 SK 的相位裁掉一半
    const phaseSpan = s.topology.id === 'sallen_key' ? 180 : 90;
    const pyPhase = (deg) => phaseTop + (0 - deg) / phaseSpan * phaseH;

    // 网格
    ctx.strokeStyle = '#e9eef5';
    ctx.lineWidth = 1;
    ctx.fillStyle = '#7d8b9b';
    ctx.font = '10px ui-monospace, Menlo, monospace';
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    const step = magH < 200 ? 20 : 10;
    for (let db = lo; db <= hi; db += step) {
      const y = pyMag(db);
      ctx.beginPath(); ctx.moveTo(L, y); ctx.lineTo(w - R, y); ctx.stroke();
      ctx.fillText(`${db}`, L - 6, y);
    }
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    for (let dec = Math.floor(lx0); dec <= Math.ceil(lx1); dec += 1) {
      for (const mult of [1, 2, 5]) {
        const fv = mult * 10 ** dec;
        if (fv < f0 || fv > f1) continue;
        const x = px(fv);
        if (mult !== 1) {
          ctx.strokeStyle = '#f4f7fb';
          ctx.beginPath(); ctx.moveTo(x, T); ctx.lineTo(x, phaseTop + phaseH); ctx.stroke();
        }
        if (mult === 1 || (f1 / f0 < 50)) {
          ctx.fillStyle = '#7d8b9b';
          ctx.fillText(niceHz(fv).replace(' ', ''), x, h - B + 7);
        }
      }
    }

    // 容差包络
    const band = new Path2D();
    let started = false;
    for (let i = 0; i < f.length; i += 1) {
      const x = px(f[i]), y = pyMag(sw.band_max_db[i]);
      if (!started) { band.moveTo(x, y); started = true; } else band.lineTo(x, y);
    }
    for (let i = f.length - 1; i >= 0; i -= 1) {
      band.lineTo(px(f[i]), pyMag(sw.band_min_db[i]));
    }
    band.closePath();
    ctx.fillStyle = 'rgba(110, 156, 214, .24)';
    ctx.fill(band);

    // MC 区间
    if (s.mc && s.mc.fc_p05_hz) {
      const x0 = px(s.mc.fc_p05_hz), x1 = px(s.mc.fc_p95_hz);
      ctx.fillStyle = 'rgba(214, 158, 46, .13)';
      ctx.fillRect(x0, T, Math.max(1, x1 - x0), magH + gap + phaseH);
    }

    // -3dB
    ctx.strokeStyle = 'rgba(79, 138, 91, .55)';
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    ctx.moveTo(L, pyMag(-3)); ctx.lineTo(w - R, pyMag(-3));
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = '#4f8a5b';
    ctx.textAlign = 'left'; ctx.textBaseline = 'bottom';
    ctx.fillText('-3 dB', L + 3, pyMag(-3) - 2);

    // 名义幅频
    ctx.strokeStyle = '#b4232c';
    ctx.lineWidth = 2;
    ctx.beginPath();
    for (let i = 0; i < f.length; i += 1) {
      const x = px(f[i]), y = pyMag(sw.mag_db[i]);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    }
    ctx.stroke();

    // 相频
    ctx.strokeStyle = '#2f6fed';
    ctx.lineWidth = 1.3;
    ctx.setLineDash([3, 2]);
    ctx.beginPath();
    for (let i = 0; i < f.length; i += 1) {
      const x = px(f[i]), y = pyPhase(sw.phase_deg[i]);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    }
    ctx.stroke();
    ctx.setLineDash([]);

    // fc 标线
    if (sw.fc_nominal_hz) {
      const x = px(sw.fc_nominal_hz);
      ctx.strokeStyle = 'rgba(79, 138, 91, .8)';
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(x, T); ctx.lineTo(x, phaseTop + phaseH); ctx.stroke();
      ctx.fillStyle = '#4f8a5b';
      ctx.textAlign = 'left'; ctx.textBaseline = 'top';
      ctx.fillText(`fc ${niceHz(sw.fc_nominal_hz)}`, x + 4, T + 2);
    }

    // SK：f0 与 fc 不是一个点（Q>1/√2 时 fc>f0），两条线都画才不会把峰值骗过去
    if (s.topology.id === 'sallen_key' && s.result?.f0_hz) {
      const x = px(s.result.f0_hz);
      ctx.strokeStyle = 'rgba(47, 111, 237, .45)';
      ctx.lineWidth = 1;
      ctx.setLineDash([2, 3]);
      ctx.beginPath(); ctx.moveTo(x, T); ctx.lineTo(x, phaseTop + phaseH); ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = '#2f6fed';
      ctx.textAlign = 'right'; ctx.textBaseline = 'top';
      ctx.fillText(`f0 ${niceHz(s.result.f0_hz)}`, x - 4, T + 2);
    }

    // 轴
    ctx.fillStyle = '#7d8b9b';
    ctx.textAlign = 'left'; ctx.textBaseline = 'bottom';
    ctx.fillText('|H| dB', L, T - 1);
    ctx.textAlign = 'right'; ctx.textBaseline = 'top';
    ctx.fillText('0°', L - 6, phaseTop);
    ctx.fillText('-90°', L - 6, phaseTop + (90 / phaseSpan) * phaseH - 10);
    if (phaseSpan >= 180) {
      ctx.fillText('-180°', L - 6, phaseTop + phaseH - 10);
    }

    // hover 十字线
    if (hover >= 0 && hover < f.length) {
      const x = px(f[hover]);
      ctx.strokeStyle = 'rgba(24, 36, 48, .28)';
      ctx.setLineDash([2, 2]);
      ctx.beginPath(); ctx.moveTo(x, T); ctx.lineTo(x, phaseTop + phaseH); ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = '#b4232c';
      ctx.beginPath(); ctx.arc(x, pyMag(sw.mag_db[hover]), 3, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = '#2f6fed';
      ctx.beginPath(); ctx.arc(x, pyPhase(sw.phase_deg[hover]), 3, 0, Math.PI * 2); ctx.fill();
    }

    els.chart._map = { L, R, f0, f1, px, f };
  }

  function drawLdo(s) {
    const { ctx, w, h } = fitCanvas();
    ctx.clearRect(0, 0, w, h);
    const r = s.result;
    const ec = s.esr_curve || {};
    const L = 56, R = 18, T = 16;
    const gaugeH = 96;
    const plotH = Math.max(90, h - T - gaugeH - 16);
    const plotW = w - L - R;

    // 背景提示：这条曲线是查表，不是仿真（ADR-030）
    ctx.font = '11px -apple-system, "PingFang SC", sans-serif';
    ctx.fillStyle = '#7d8b9b';
    ctx.textAlign = 'left'; ctx.textBaseline = 'bottom';
    ctx.fillText('ESR(f) 来自参数表曲线（厂商数据）· 不是仿真', L, T - 3);

    const pts = ec.points || [];
    if (!pts.length) {
      ctx.fillStyle = '#b4232c';
      ctx.textBaseline = 'middle';
      ctx.fillText(`ESR 曲线不可评估：${ec.reason || '缺数据'}`, L, T + plotH / 2);
    } else {
      const f0 = pts[0][0], f1 = pts[pts.length - 1][0];
      const lx0 = Math.log10(f0), lx1 = Math.log10(f1);
      const vals = pts.map((p) => p[1]);
      const win = ec.window_ohm;
      const all = win ? [...vals, win[0], win[1]] : vals;
      const lv0 = Math.log10(Math.min(...all)) - 0.15;
      const lv1 = Math.log10(Math.max(...all)) + 0.15;
      const px = (fv) => L + (Math.log10(fv) - lx0) / (lx1 - lx0) * plotW;
      const py = (v) => T + (lv1 - Math.log10(v)) / (lv1 - lv0) * plotH;

      // 网格：频率十倍频 + ESR 十倍频
      ctx.strokeStyle = '#eef2f7';
      ctx.lineWidth = 1;
      for (let dec = Math.ceil(lx0); dec <= Math.floor(lx1); dec += 1) {
        const x = px(10 ** dec);
        ctx.beginPath(); ctx.moveTo(x, T); ctx.lineTo(x, T + plotH); ctx.stroke();
      }
      ctx.fillStyle = '#7d8b9b';
      ctx.font = '10px ui-monospace, Menlo, monospace';
      ctx.textAlign = 'center'; ctx.textBaseline = 'top';
      for (let dec = Math.ceil(lx0); dec <= Math.floor(lx1); dec += 1) {
        ctx.fillText(niceHz(10 ** dec).replace(' ', ''), px(10 ** dec), T + plotH + 4);
      }
      ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
      for (let dec = Math.ceil(lv0); dec <= Math.floor(lv1); dec += 1) {
        const y = py(10 ** dec);
        ctx.beginPath(); ctx.moveTo(L, y); ctx.lineTo(L + plotW, y); ctx.stroke();
        ctx.fillText(fmtOhm(10 ** dec), L - 6, y);
      }

      // 手册窗口：一条带（上下界）
      if (win) {
        const yTop = py(win[1]), yBot = py(win[0]);
        ctx.fillStyle = 'rgba(79, 138, 91, .16)';
        ctx.fillRect(L, yTop, plotW, Math.max(2, yBot - yTop));
        ctx.strokeStyle = 'rgba(79, 138, 91, .7)';
        ctx.setLineDash([5, 3]);
        ctx.beginPath(); ctx.moveTo(L, yTop); ctx.lineTo(L + plotW, yTop);
        ctx.moveTo(L, yBot); ctx.lineTo(L + plotW, yBot); ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = '#4f8a5b';
        ctx.textAlign = 'left'; ctx.textBaseline = 'bottom';
        ctx.fillText(`手册上限 ${fmtOhm(win[1])}`, L + 4, yTop - 2);
        ctx.textBaseline = 'top';
        ctx.fillText(`手册下限 ${fmtOhm(win[0])}`, L + 4, yBot + 2);
      }

      // ESR 曲线
      ctx.strokeStyle = '#b4232c';
      ctx.lineWidth = 2;
      ctx.beginPath();
      pts.forEach(([fv, rv], i) => {
        const x = px(fv), y = py(rv);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.stroke();

      // 自谐振谷
      if (ec.band) {
        const x = px(ec.band.min_at_hz), y = py(ec.band.min_ohm);
        ctx.fillStyle = '#b4232c';
        ctx.beginPath(); ctx.arc(x, y, 3, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = '#66778a';
        ctx.textAlign = x > w - 150 ? 'right' : 'left';
        ctx.textBaseline = 'bottom';
        ctx.fillText(`最低 ${fmtOhm(ec.band.min_ohm)} @ ${niceHz(ec.band.min_at_hz)}`,
          x + (x > w - 150 ? -6 : 6), y - 4);
      }

      // 判定频点
      if (ec.marker_hz) {
        const x = px(ec.marker_hz);
        ctx.strokeStyle = '#2f6fed';
        ctx.lineWidth = 1.4;
        ctx.beginPath(); ctx.moveTo(x, T); ctx.lineTo(x, T + plotH); ctx.stroke();
        ctx.fillStyle = '#2f6fed';
        ctx.textAlign = 'left'; ctx.textBaseline = 'top';
        ctx.fillText(`判定 ${niceHz(ec.marker_hz)}`, x + 4, T + 2);
        if (ec.marker_ohm != null) {
          ctx.beginPath(); ctx.arc(x, py(ec.marker_ohm), 3.5, 0, Math.PI * 2); ctx.fill();
        }
      }
    }

    // 两条工作点刻度：Tj（含 0.8 降额线）与压差
    const gx = L, gw = plotW;
    let gy = T + plotH + 26;
    const tjMax = Number(r.tj_max_c);
    const ta = Number(r.ta_c);
    const tj = Number(r.tj_c);
    const span = Math.max(tjMax - ta, 1);
    ctx.font = '11px -apple-system, "PingFang SC", sans-serif';
    ctx.fillStyle = '#66778a';
    ctx.textAlign = 'left'; ctx.textBaseline = 'bottom';
    ctx.fillText(`Tj ${tj.toFixed(1)} ℃ / 上限 ${tjMax} ℃（Ta ${ta} ℃）`, gx, gy - 4);
    // 刻度从 Ta 起：余量按"从环境到上限"归一，与 margins 同一口径
    bar(ctx, gx, gy, gw, 10, (tj - ta) / span, tj > 0.8 * tjMax ? '#b4232c' : '#2f6fed');
    const derateX = gx + gw * ((0.8 * tjMax - ta) / span);
    ctx.strokeStyle = '#d69e2e';
    ctx.setLineDash([4, 3]);
    ctx.beginPath(); ctx.moveTo(derateX, gy - 2); ctx.lineTo(derateX, gy + 12); ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = '#a08a5f';
    ctx.textAlign = 'right'; ctx.textBaseline = 'top';
    ctx.fillText('0.8×降额', derateX - 3, gy + 13);

    gy += 42;
    const vdo = r.dropout_v;
    const head = Number(r.headroom_v);
    ctx.fillStyle = '#66778a';
    ctx.textAlign = 'left'; ctx.textBaseline = 'bottom';
    const maxV = Math.max(head, vdo || 0) * 1.25 || 1;
    ctx.fillText(`压差 ${head.toFixed(2)} V` + (vdo != null ? ` / 手册上限 ${vdo} V` : '（手册无压差点）'),
      gx, gy - 4);
    bar(ctx, gx, gy, gw, 10, head / maxV, vdo != null && head < vdo ? '#b4232c' : '#4f8a5b');
    if (vdo != null) {
      const vx = gx + gw * (vdo / maxV);
      ctx.strokeStyle = '#b4232c';
      ctx.beginPath(); ctx.moveTo(vx, gy - 2); ctx.lineTo(vx, gy + 12); ctx.stroke();
      ctx.fillStyle = '#b4232c';
      ctx.textAlign = 'right'; ctx.textBaseline = 'top';
      ctx.fillText('压差上限', vx - 3, gy + 13);
    }
  }

  function drawDivider(s) {
    const { ctx, w, h } = fitCanvas();
    ctx.clearRect(0, 0, w, h);
    const r = s.result;
    ctx.font = '12px -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif';
    ctx.fillStyle = '#66778a';

    // 简易原理图：Vin --[R1]--+--[R2]-- GND，节点 Vout；RL 虚线
    const top = Math.max(40, h * 0.16);
    const left = 70;
    const right = Math.min(w - 90, 420);
    const nodeX = Math.min(right - 120, left + 150);
    const midY = top + 64;

    ctx.strokeStyle = '#93a2b3';
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(left - 34, midY); ctx.lineTo(left, midY);
    ctx.stroke();
    ctx.fillStyle = '#66778a';
    ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
    ctx.fillText('Vin', left - 40, midY);

    rect(ctx, left, midY - 13, 52, 26, 'R1');
    ctx.beginPath(); ctx.moveTo(left + 52, midY); ctx.lineTo(nodeX, midY); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(nodeX, midY); ctx.lineTo(nodeX, midY); ctx.stroke();
    rect(ctx, nodeX, midY + 34, 52, 26, 'R2');
    ctx.beginPath(); ctx.moveTo(nodeX, midY); ctx.lineTo(nodeX, midY + 34); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(nodeX, midY + 60); ctx.lineTo(nodeX, midY + 84); ctx.stroke();
    ground(ctx, nodeX, midY + 84);

    // Vout 引出（结点在 R1/R2 支路交点，不在导线末端）
    ctx.beginPath(); ctx.moveTo(nodeX, midY); ctx.lineTo(nodeX + 96, midY); ctx.stroke();
    ctx.beginPath(); ctx.arc(nodeX, midY, 3, 0, Math.PI * 2); ctx.fillStyle = '#2f6fed'; ctx.fill();
    ctx.fillStyle = '#2f6fed';
    ctx.textAlign = 'left'; ctx.textBaseline = 'bottom';
    ctx.fillText('Vout', nodeX + 100, midY - 2);

    // 负载（虚线）
    if (r.rl_ohm) {
      ctx.strokeStyle = '#c9b48a';
      ctx.setLineDash([4, 3]);
      ctx.beginPath(); ctx.moveTo(nodeX + 120, midY); ctx.lineTo(nodeX + 120, midY + 60); ctx.stroke();
      ctx.strokeRect(nodeX + 108, midY + 60, 24, 10);
      ctx.beginPath(); ctx.moveTo(nodeX + 120, midY + 70); ctx.lineTo(nodeX + 120, midY + 84); ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = '#a08a5f';
      ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
      ctx.fillText('RL', nodeX + 138, midY + 66);
    }

    // 数值
    ctx.fillStyle = '#182430';
    ctx.textAlign = 'left'; ctx.textBaseline = 'bottom';
    ctx.font = '11px ui-monospace, Menlo, monospace';
    ctx.fillText(r.R1_human, left + 6, midY - 17);
    ctx.fillText(r.R2_human, nodeX + 6, midY + 77);

    // 输出目标 vs 实际
    const gx = 24, gy = h - 86, gw = w - 48;
    ctx.font = '12px -apple-system, "PingFang SC", sans-serif';
    ctx.fillStyle = '#66778a';
    ctx.textAlign = 'left'; ctx.textBaseline = 'bottom';
    ctx.fillText(`Vout 目标 ${r.vout_target} V · 实际 ${r.vout_actual.toFixed(4)} V`, gx, gy - 8);
    const maxV = Math.max(r.vout_target, r.vout_actual, r.vin) * 1.05;
    bar(ctx, gx, gy, gw, 12, r.vout_actual / maxV, '#2f6fed');
    ctx.fillStyle = '#93a2b3';
    ctx.textBaseline = 'top';
    ctx.fillText(`Vin ${r.vin} V`, gx, gy + 18);
    ctx.textAlign = 'right';
    ctx.fillText(`偏差 ${r.vout_error_pct.toFixed(2)}%`, gx + gw, gy + 18);
  }

  function rect(ctx, x, y, w, h, label) {
    ctx.strokeStyle = '#93a2b3';
    ctx.lineWidth = 1.5;
    ctx.fillStyle = '#fff';
    ctx.beginPath();
    if (ctx.roundRect) ctx.roundRect(x, y, w, h, 4); else ctx.rect(x, y, w, h);
    ctx.fill(); ctx.stroke();
    ctx.fillStyle = '#66778a';
    ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    ctx.fillText(label, x + w / 2, y + h / 2);
  }

  function ground(ctx, x, y) {
    ctx.strokeStyle = '#93a2b3';
    ctx.beginPath();
    ctx.moveTo(x - 12, y); ctx.lineTo(x + 12, y);
    ctx.moveTo(x - 7, y + 5); ctx.lineTo(x + 7, y + 5);
    ctx.moveTo(x - 3, y + 10); ctx.lineTo(x + 3, y + 10);
    ctx.stroke();
  }

  function bar(ctx, x, y, w, h, frac, color) {
    ctx.fillStyle = '#e9eef5';
    ctx.fillRect(x, y, w, h);
    ctx.fillStyle = color;
    ctx.fillRect(x, y, Math.max(1, w * Math.max(0, Math.min(1, frac))), h);
  }

  // hover 交互
  function onMove(ev) {
    const s = lastState;
    if (!s || !s.sweep) return;
    const map = els.chart._map;
    if (!map) return;
    const box = els.chart.getBoundingClientRect();
    const x = ev.clientX - box.left;
    const t = (x - map.L) / (box.width - map.L - map.R);
    if (t < 0 || t > 1) { hover = -1; hideTooltip(); drawSweep(s); return; }
    const target = map.f0 * 10 ** (t * (Math.log10(map.f1) - Math.log10(map.f0)));
    let best = 0, bd = Infinity;
    for (let i = 0; i < map.f.length; i += 1) {
      const d = Math.abs(Math.log10(map.f[i]) - Math.log10(target));
      if (d < bd) { bd = d; best = i; }
    }
    hover = best;
    drawSweep(s);
    const fv = s.sweep.f_hz[best];
    const db = s.sweep.mag_db[best];
    const ph = s.sweep.phase_deg[best];
    els.tooltip.hidden = false;
    els.tooltip.replaceChildren();
    els.tooltip.append(el('div', '', `f = ${niceHz(fv)}`));
    els.tooltip.append(el('div', 'tt-dim', `|H| = ${db.toFixed(2)} dB`));
    els.tooltip.append(el('div', 'tt-dim', `φ = ${ph.toFixed(1)}°`));
    const tw = els.tooltip.offsetWidth;
    els.tooltip.style.left = `${Math.min(box.width - tw - 6, Math.max(4, x + 12))}px`;
    els.tooltip.style.top = '10px';
  }

  function hideTooltip() { els.tooltip.hidden = true; }

  // ---------------------------------------------------------------- 选择器 / 事件

  function fillAllSelects(s) {
    const inputs = s.inputs || {};
    fillSelect(els.rPart, 'resistor', inputs.r_part || els.rPart.value);
    fillSelect(els.cPart, 'capacitor', inputs.c_part || els.cPart.value);
    fillSelect(els.r1Part, 'resistor', inputs.r1_part || els.r1Part.value);
    fillSelect(els.r2Part, 'resistor', inputs.r2_part || els.r2Part.value);
    fillSelect(els.skR1, 'resistor', inputs.r1_part || els.skR1.value);
    fillSelect(els.skR2, 'resistor', inputs.r2_part || els.skR2.value);
    fillSelect(els.skC1, 'capacitor', inputs.c1_part || els.skC1.value);
    fillSelect(els.skC2, 'capacitor', inputs.c2_part || els.skC2.value);
    fillSelect(els.skOpamp, 'opamp', inputs.opamp_part || els.skOpamp.value);
    fillLdoSelect(els.ldoPart, inputs.part || els.ldoPart.value);
    fillSelect(els.ldoCout, 'capacitor', inputs.cout_part || els.ldoCout.value);
    fillSelect(els.ldoCin, 'capacitor', inputs.cin_part || els.ldoCin.value);
    fillSelect(els.ldoCbyp, 'capacitor', inputs.cbyp_part || els.ldoCbyp.value);
  }

  function fillLdoSelect(sel, keep) {
    if (!sel) return;
    const cur = keep || sel.value;
    sel.replaceChildren();
    const none = el('option', '', '— 不绑定 —');
    none.value = '';
    sel.append(none);
    for (const p of ldos) {
      const o = el('option', '', `${p.lcsc} · ${p.mpn}`);
      const win = p.esr_window_ohm;
      o.title = [
        `${p.manufacturer} ${p.package}`,
        `${Number(p.vout_v).toFixed(1)} V / ${p.iout_max_a} A`,
        win ? `ESR 窗口 ${fmtOhm(win[0])}–${fmtOhm(win[1])}` : '手册没有 ESR 窗口（稳定性不可评估）',
        `θJA ${p.theta_ja_c_per_w} ℃/W`,
      ].filter(Boolean).join(' · ');
      o.value = p.lcsc;
      sel.append(o);
    }
    if (cur && Array.from(sel.options).some((o) => o.value === cur)) sel.value = cur;
  }

  function fillSelect(sel, kind, keep) {
    if (!sel) return;
    const cur = keep || sel.value;
    sel.replaceChildren();
    const none = el('option', '', kind === 'opamp' ? '— 不绑定运放 —' : '— 不绑定 —');
    none.value = '';
    sel.append(none);
    if (kind === 'opamp') {
      for (const p of opamps) {
        const specs = p.specs || {};
        const o = el('option', '', `${p.lcsc} · ${p.mpn}`);
        o.title = [`${p.manufacturer} ${p.package}`,
          specs.gbw_hz ? `GBW ${fmtHz(specs.gbw_hz)}` : '',
          specs.sr_v_per_s ? `SR ${(specs.sr_v_per_s / 1e6).toFixed(1)} V/µs` : '',
          specs.iout_a ? `Iout ${(specs.iout_a * 1e3).toFixed(0)} mA` : '',
        ].filter(Boolean).join(' · ');
        o.value = p.lcsc;
        sel.append(o);
      }
    } else {
      for (const p of catalog.filter((x) => x.kind === kind)) {
        const flag = kind === 'capacitor' && !p.has_dc_bias ? ' ⚠' : '';
        const o = el('option', '', `${p.lcsc} · ${p.value}${flag}`);
        o.title = [p.mpn, p.tolerance, p.voltage_rating,
          kind === 'capacitor' && !p.has_dc_bias ? '无偏压曲线' : ''].filter(Boolean).join(' · ');
        o.value = p.lcsc;
        sel.append(o);
      }
    }
    if (cur && Array.from(sel.options).some((o) => o.value === cur)) sel.value = cur;
  }

  function applyTopoUI(next) {
    topo = next;
    els.tabs.forEach((t) => {
      const on = t.dataset.topo === next;
      t.classList.toggle('is-active', on);
      t.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    els.formRc.hidden = next !== 'rc_lpf';
    els.formDivider.hidden = next !== 'divider';
    els.formSk.hidden = next !== 'sallen_key';
    els.formLdo.hidden = next !== 'ldo_stability';
    els.chartTitle.textContent = next === 'divider' ? '工作点'
      : next === 'ldo_stability' ? 'ESR(f) · 手册窗口 · 工作点'
      : '幅频 / 相频';
    document.getElementById('legend').hidden =
      next === 'divider' || next === 'ldo_stability';
    // LDO 没有 AC/瞬态网表：按钮存在即为误导，直接禁用并说明（ADR-030）
    els.xcheckBtn.disabled = next === 'ldo_stability';
    els.xcheckBtn.title = next === 'ldo_stability'
      ? 'LDO 没有 AC/瞬态网表可对拍：判据是压差/结温/手册窗口'
      : '同一组元件值，解析 vs ngspice';
  }

  function switchTopo(next) {
    applyTopoUI(next);
    clearXcheck();
    hideTooltip();
    hover = -1;
    requestUpdate(true);
  }

  function applyDefaults() {
    if (topo === 'rc_lpf') {
      const d = DEFAULTS.rc_lpf;
      els.fc.value = d.fc; els.rs.value = d.rs; els.rl.value = d.rl;
      els.biasV.value = d.bias_v; els.temp.value = d.temp;
      els.mc.value = d.mc; els.dist.value = d.dist;
      setSelect(els.rPart, d.r_part);
      setSelect(els.cPart, d.c_part);
    } else if (topo === 'divider') {
      const d = DEFAULTS.divider;
      els.vin.value = d.vin; els.vout.value = d.vout; els.dRl.value = d.rl;
      els.iMa.value = d.i_ma;
      setSelect(els.r1Part, d.r1_part);
      setSelect(els.r2Part, d.r2_part);
    } else if (topo === 'ldo_stability') {
      const d = DEFAULTS.ldo_stability;
      els.ldoVin.value = d.vin; els.ldoIout.value = d.iout; els.ldoTa.value = d.ta;
      els.ldoEsrFreq.value = d.esr_freq;
      setSelect(els.ldoPart, d.part);
      setSelect(els.ldoCout, d.cout_part);
      setSelect(els.ldoCin, d.cin_part);
      setSelect(els.ldoCbyp, d.cbyp_part);
      setSelect(els.ldoEn, d.en_mode);
    } else {
      const d = DEFAULTS.sallen_key;
      els.skFc.value = d.fc; els.skQ.value = d.q; els.skRs.value = d.rs;
      els.skRl.value = d.rl; els.skVoutPk.value = d.vout_pk;
      els.skMc.value = d.mc; els.skDist.value = d.dist;
      setSelect(els.skR1, d.r1_part);
      setSelect(els.skR2, d.r2_part);
      setSelect(els.skC1, d.c1_part);
      setSelect(els.skC2, d.c2_part);
      setSelect(els.skOpamp, d.opamp_part);
    }
  }

  function setSelect(sel, value) {
    if (!sel || !value) return;
    const hit = Array.from(sel.options).find((o) => o.value === value);
    if (hit) sel.value = value;
  }

  function showBanner(text, kind) {
    els.banner.hidden = false;
    els.banner.className = 'banner' + (kind === 'warn' ? ' warn' : '');
    setText(els.banner, text);
  }

  function hideBanner() { els.banner.hidden = true; }

  // ---------------------------------------------------------------- SPICE 对拍

  function clearXcheck() {
    if (!els.xcheckOut.hidden) {
      els.xcheckOut.hidden = true;
      els.xcheckOut.replaceChildren();
    }
    if (!xcheckBusy) {
      els.fidelity.textContent = 'analytic';
      els.fidelity.className = 'pill';
    }
  }

  async function runXcheck() {
    if (xcheckBusy) return;
    xcheckBusy = true;
    els.xcheckBtn.disabled = true;
    els.xcheckBtn.textContent = '对拍中…';
    try {
      const resp = await fetch(api('/api/xcheck'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...AUTH },
        body: JSON.stringify(readForm()),
      });
      const data = await resp.json();
      if (!resp.ok || data.ok === false) {
        throw new Error(data.error || `HTTP ${resp.status}`);
      }
      renderXcheck(data);
      els.fidelity.textContent = 'spice';
      els.fidelity.className = 'pill spice';
    } catch (err) {
      els.xcheckOut.hidden = false;
      els.xcheckOut.replaceChildren(el('div', 'fine',
        `SPICE 对拍不可用：${err.message}。保真度仍是 analytic（跑不起来不算一致）。`));
      els.fidelity.textContent = 'analytic';
      els.fidelity.className = 'pill';
    } finally {
      xcheckBusy = false;
      els.xcheckBtn.disabled = false;
      els.xcheckBtn.textContent = 'SPICE 对拍';
    }
  }

  function renderXcheck(data) {
    els.xcheckOut.hidden = false;
    els.xcheckOut.replaceChildren();
    const head = el('div', 'fine');
    head.append(document.createTextNode(
      `ngspice ${data.engine?.version || ''} · 结论 `));
    const v = el('b', '', data.verdict || '—');
    v.style.color = data.verdict === 'match' ? 'var(--green)' : 'var(--red)';
    head.append(v);
    els.xcheckOut.append(head);

    const table = el('table');
    const thead = el('thead');
    const tr = el('tr');
    for (const h of ['判据', '实测', '阈值', '结果']) tr.append(el('th', '', h));
    thead.append(tr);
    table.append(thead);
    const tb = el('tbody');
    for (const c of data.criteria || []) {
      const row = el('tr');
      row.append(el('td', '', c.name));
      row.append(el('td', '', c.value == null ? '—' : String(c.value)));
      row.append(el('td', '', c.limit == null ? '—' : String(c.limit)));
      row.append(el('td', c.pass ? 'ok' : 'no', c.pass ? '✓' : '✗'));
      tb.append(row);
    }
    table.append(tb);
    els.xcheckOut.append(table);
  }

  // ---------------------------------------------------------------- 初始化

  function bind() {
    els.tabs.forEach((t) => t.addEventListener('click', () => switchTopo(t.dataset.topo)));
    els.reset.addEventListener('click', () => { applyDefaults(); requestUpdate(true); });
    for (const node of [els.formRc, els.formDivider, els.formSk, els.formLdo]) {
      node.addEventListener('input', scheduleUpdate);
      node.addEventListener('change', scheduleUpdate);
    }
    els.xcheckBtn.addEventListener('click', runXcheck);
    els.chart.addEventListener('mousemove', onMove);
    els.chart.addEventListener('mouseleave', () => {
      hover = -1; hideTooltip();
      if (lastState && lastState.sweep) drawSweep(lastState);
    });
    new ResizeObserver(() => {
      if (lastState) renderChart(lastState);
    }).observe(els.chart.parentElement);
  }

  // 前端错误也要可见：静默失败会让"图是空的"变成猜谜
  window.addEventListener('error', (ev) => {
    showBanner(`面板脚本错误：${ev.message}`, 'warn');
  });
  window.addEventListener('unhandledrejection', (ev) => {
    showBanner(`面板请求失败：${ev.reason && ev.reason.message ? ev.reason.message : ev.reason}`, 'warn');
  });

  // 允许 EDA 用 URL 带上工作点（例如从画布点开时直接定位到 5V 偏压）
  function applyQueryOverrides() {
    const q = new URLSearchParams(location.search);
    if (topo === 'sallen_key') {
      if (q.get('fc')) els.skFc.value = q.get('fc');
      if (q.get('q')) els.skQ.value = q.get('q');
      if (q.get('r1part')) setSelect(els.skR1, q.get('r1part'));
      if (q.get('r2part')) setSelect(els.skR2, q.get('r2part'));
      if (q.get('c1part')) setSelect(els.skC1, q.get('c1part'));
      if (q.get('c2part')) setSelect(els.skC2, q.get('c2part'));
      if (q.get('opamp')) setSelect(els.skOpamp, q.get('opamp'));
      return;
    }
    if (topo === 'ldo_stability') {
      if (q.get('vin')) els.ldoVin.value = q.get('vin');
      if (q.get('iout')) els.ldoIout.value = q.get('iout');
      if (q.get('ta')) els.ldoTa.value = q.get('ta');
      if (q.get('part')) setSelect(els.ldoPart, q.get('part'));
      if (q.get('cout')) setSelect(els.ldoCout, q.get('cout'));
      return;
    }
    if (q.get('fc')) els.fc.value = q.get('fc');
    if (q.get('cpart')) setSelect(els.cPart, q.get('cpart'));
    if (q.get('bias')) els.biasV.value = q.get('bias');
  }

  async function boot() {
    // 先把料号目录拿回来：否则第一次 update 时下拉框还是空的，
    // 服务端只能按"不绑定"自由选值，用户会看到一组没料号的理想解。
    try {
      const resp = await fetch(api('/api/catalog'), { headers: AUTH });
      const data = await resp.json();
      catalog = data.items || [];
      opamps = data.opamps || [];
      ldos = data.ldos || [];
    } catch (err) {
      showBanner(`料号目录加载失败：${err.message}`, 'warn');
    }
    fillAllSelects({ inputs: {} });
    applyDefaults();
    applyQueryOverrides();
    connect();
  }

  applyTopoUI(topo);
  bind();
  boot();
})();
