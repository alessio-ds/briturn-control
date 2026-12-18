/* Briturn Control — local UI.  Talks only to the same-origin Python server. */
(() => {
  'use strict';

  const POLL_MS = 5000;
  const SETTLE_MS = 1800;
  const ALLOWED_TABS = new Set(['color', 'white', 'brightness', 'effect']);

  const state = {
    meta: null,
    records: new Map(), // host -> record
    cards: new Map(), // host -> card element
    busy: new Set(),
    loading: false,
    loadingLabel: null,
    pollTimer: null,
    toastHideTimer: null,
    toastClearTimer: null,
    cardSeq: 0,
  };

  const els = {};

  // ------------------------------------------------------------------ //
  // Small helpers
  // ------------------------------------------------------------------ //

  function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, (char) => ({
      '&': '&amp;',
      '<': '&lt;',
      '>': '&gt;',
      '"': '&quot;',
      "'": '&#39;',
    }[char]));
  }

  function clamp(value, min, max) {
    return Math.min(max, Math.max(min, Number(value)));
  }

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  function hex(value) {
    return Number(value).toString(16).padStart(2, '0');
  }

  function rgbToHex(rgb) {
    const channels = (rgb || []).slice(0, 3).map((channel) => {
      const number = Number(channel);
      return Number.isFinite(number) ? Math.max(0, Math.min(255, Math.round(number))) : 0;
    });
    return `#${channels.map((channel) => channel.toString(16).padStart(2, '0')).join('')}`;
  }

  function kelvinTint(kelvin) {
    const t = clamp((Number(kelvin) - 2700) / 3800, 0, 1);
    const warm = [255, 205, 140];
    const cool = [205, 230, 255];
    const channels = warm.map((channel, index) => Math.round(channel + (cool[index] - channel) * t));
    return `rgb(${channels[0]}, ${channels[1]}, ${channels[2]})`;
  }

  function kelvinPreview(kelvin, disabled) {
    const swatch = document.createElement('span');
    swatch.className = 'kelvin-preview';
    swatch.style.background = kelvinTint(kelvin);
    swatch.setAttribute('aria-hidden', 'true');
    const text = document.createElement('span');
    text.textContent = `Preview ${Number(kelvin)} K`;
    swatch.appendChild(text);
    swatch.classList.toggle('is-disabled', Boolean(disabled));
    return swatch;
  }

  function numberValue(input, fallback) {
    const value = Number(input && input.value);
    return Number.isFinite(value) ? Math.round(value) : fallback;
  }

  async function requestJson(url, options) {
    const response = await fetch(url, {
      cache: 'no-store',
      ...options,
    });
    let data;
    try {
      data = await response.json();
    } catch (error) {
      throw new Error(`The server returned HTTP ${response.status}.`);
    }
    if (!response.ok || (data && data.error)) {
      throw new Error((data && data.error) || `Request failed (HTTP ${response.status}).`);
    }
    return data;
  }

  function api(url) {
    return requestJson(url);
  }

  function postAction(payload) {
    return requestJson('/api/action', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
  }

  // ------------------------------------------------------------------ //
  // Notifications
  // ------------------------------------------------------------------ //

  function toast(message, kind = '') {
    if (!els.toast) return;
    clearTimeout(state.toastHideTimer);
    clearTimeout(state.toastClearTimer);
    els.toast.textContent = message;
    els.toast.className = 'toast';
    if (kind) els.toast.classList.add(`is-${kind}`);
    // Force a reflow so rapid repeated toasts still animate in.
    void els.toast.offsetWidth;
    els.toast.classList.add('is-visible');
    state.toastHideTimer = setTimeout(() => {
      els.toast.classList.remove('is-visible');
    }, 5200);
    state.toastClearTimer = setTimeout(() => {
      if (!els.toast.classList.contains('is-visible')) els.toast.textContent = '';
    }, 5600);
  }

  function showBanner(message) {
    if (!els.banner) return;
    els.banner.textContent = message;
    els.banner.hidden = false;
  }

  function hideBanner() {
    if (!els.banner) return;
    els.banner.textContent = '';
    els.banner.hidden = true;
  }

  // ------------------------------------------------------------------ //
  // Global state UI
  // ------------------------------------------------------------------ //

  function anyPending() {
    for (const record of state.records.values()) {
      if (record.pending) return true;
    }
    return false;
  }

  function setBusy(key, busy) {
    if (busy) state.busy.add(key);
    else state.busy.delete(key);
    updateGlobalControls();
  }

  function setLoading(loading, label) {
    state.loading = Boolean(loading);
    state.loadingLabel = loading ? (label || 'Scanning the LAN…') : null;
    if (els.bulbs) els.bulbs.setAttribute('aria-busy', String(Boolean(loading)));
    updateSummary();
    updateEmpty();
    updateGlobalControls();
  }

  function updateGlobalControls() {
    if (!els.allOn) return;
    const busy = state.busy.size > 0 || anyPending();
    const hasRecords = state.records.size > 0;
    els.allOn.disabled = busy || !hasRecords;
    els.allOff.disabled = busy || !hasRecords;
    els.refresh.disabled = busy;
    if (els.scanButton) els.scanButton.disabled = busy;
  }

  function updateSummary() {
    if (!els.summary) return;
    if (state.loading) {
      els.summary.textContent = state.loadingLabel || 'Scanning the LAN…';
      return;
    }
    const records = [...state.records.values()];
    if (records.length === 0) {
      els.summary.textContent = 'No bulbs found yet.';
      return;
    }
    let on = 0;
    let off = 0;
    let unreachable = 0;
    for (const record of records) {
      if (record.error || !record.state) unreachable += 1;
      else if (record.state.is_on) on += 1;
      else off += 1;
    }
    const parts = [`${records.length} bulb${records.length === 1 ? '' : 's'}`];
    if (on) parts.push(`${on} on`);
    if (off) parts.push(`${off} off`);
    if (unreachable) parts.push(`${unreachable} unreachable`);
    els.summary.textContent = parts.join(' · ');
  }

  function updateEmpty() {
    if (!els.bulbs || !els.empty) return;
    const noRecords = state.records.size === 0;
    els.bulbs.hidden = noRecords;
    els.empty.hidden = !(noRecords && !state.loading);
  }

  // ------------------------------------------------------------------ //
  // API data -> browser state
  // ------------------------------------------------------------------ //

  function createRecord(host) {
    return {
      host,
      state: null,
      error: null,
      pending: false,
      dirty: false,
      activeTab: 'color',
      lastSeen: null,
    };
  }

  function applyStatus(payload, options = {}) {
    const { replace = false, resetDirty = false } = options;
    const bulbs = Array.isArray(payload && payload.bulbs) ? payload.bulbs : [];
    const errors = Array.isArray(payload && payload.errors) ? payload.errors : [];

    if (replace) {
      for (const card of state.cards.values()) card.remove();
      state.records.clear();
      state.cards.clear();
      hideBanner();
    }

    for (const bulb of bulbs) {
      if (!bulb || typeof bulb.host !== 'string') continue;
      let record = state.records.get(bulb.host);
      if (!record) {
        record = createRecord(bulb.host);
        state.records.set(bulb.host, record);
        ensureCard(record);
      }
      record.state = bulb;
      record.error = null;
      record.lastSeen = Date.now();
      if (replace || resetDirty) record.dirty = false;
      renderCard(record);
    }

    for (const entry of errors) {
      if (!entry || typeof entry.host !== 'string') continue;
      if (entry.host === '<discovery>') {
        if (bulbs.length === 0 && state.records.size === 0) {
          showBanner(entry.error || 'No bulbs were found on the LAN.');
        }
        continue;
      }
      let record = state.records.get(entry.host);
      if (!record) {
        record = createRecord(entry.host);
        state.records.set(entry.host, record);
        ensureCard(record);
      }
      record.error = entry.error || 'The bulb did not answer.';
      renderCard(record);
    }

    if (replace && bulbs.length > 0) hideBanner();
    updateSummary();
    updateEmpty();
    updateGlobalControls();
  }

  async function refreshHosts(hosts, options = {}) {
    if (!hosts || hosts.length === 0) return;
    const { resetDirty = false } = options;
    const query = encodeURIComponent(hosts.join(','));
    const data = await api(`/api/status?hosts=${query}`);
    applyStatus(data, { replace: false, resetDirty });
  }

  // ------------------------------------------------------------------ //
  // Card construction
  // ------------------------------------------------------------------ //

  function cardTemplate(host) {
    state.cardSeq += 1;
    const p = `card-${state.cardSeq}`;
    const safeHost = escapeHtml(host);
    return `
      <article class="bulb-card is-off" data-host="${safeHost}">
        <div class="card-glow" aria-hidden="true"></div>
        <div class="bulb-head">
          <div class="bulb-id">
            <span class="status-dot" data-field="dot" aria-hidden="true"></span>
            <div>
              <h2 class="host">${safeHost}</h2>
              <p class="meta" data-field="meta">Waiting for state…</p>
            </div>
          </div>
          <span class="badge badge-off" data-field="badge">Off</span>
        </div>

        <div class="state-grid">
          <div class="state-tile">
            <span class="state-label">Power</span>
            <span class="state-value" data-field="power">—</span>
            <span class="state-sub" data-field="power-sub">—</span>
          </div>
          <div class="state-tile">
            <span class="state-label">Light</span>
            <span class="state-value color-state"><span class="swatch" data-field="swatch" aria-hidden="true"></span><span data-field="light">—</span></span>
            <span class="state-sub" data-field="light-sub">—</span>
            <span class="mini-bar" aria-hidden="true"><span data-field="brightness-bar"></span></span>
          </div>
          <div class="state-tile">
            <span class="state-label">Effect</span>
            <span class="state-value" data-field="effect">None</span>
            <span class="state-sub" data-field="effect-sub">static</span>
          </div>
          <div class="state-tile">
            <span class="state-label">Mode</span>
            <span class="state-value" data-field="mode">—</span>
            <span class="state-sub" data-field="mode-sub">—</span>
          </div>
        </div>

        <div class="power-row">
          <button type="button" class="btn btn-on" data-action="on">On</button>
          <button type="button" class="btn btn-off" data-action="off">Off</button>
          <button type="button" class="btn btn-toggle" data-action="toggle">Toggle</button>
        </div>

        <div class="card-error" data-field="card-error" role="alert" hidden></div>

        <div class="tabs" role="tablist" aria-label="Control mode">
          <button type="button" class="tab is-active" role="tab" aria-selected="true" tabindex="0" data-tab="color">Color</button>
          <button type="button" class="tab" role="tab" aria-selected="false" tabindex="-1" data-tab="white">White</button>
          <button type="button" class="tab" role="tab" aria-selected="false" tabindex="-1" data-tab="brightness">Brightness</button>
          <button type="button" class="tab" role="tab" aria-selected="false" tabindex="-1" data-tab="effect">Effect</button>
        </div>

        <form class="tab-panel" role="tabpanel" data-panel="color" data-form="color" autocomplete="off">
          <div class="field">
            <label class="field-label" for="${p}-color-text">Colour</label>
            <div class="color-row">
              <input class="color-picker" id="${p}-color-picker" type="color" data-input="color-picker" aria-label="Colour picker" value="#ffb84d">
              <input class="text-input" id="${p}-color-text" type="text" data-input="color-text" value="#ffb84d" placeholder="#ffb84d or a colour name" spellcheck="false" autocomplete="off">
            </div>
            <p class="hint">Pick a colour or type a hex value/name. RGB brightness scales the channels.</p>
          </div>
          <div class="range-field">
            <div class="range-head">
              <label for="${p}-color-brightness">Brightness</label>
              <output for="${p}-color-brightness" data-output="color-brightness">100%</output>
            </div>
            <input id="${p}-color-brightness" type="range" min="1" max="100" step="1" value="100" data-input="color-brightness" aria-label="RGB brightness, 1 to 100 percent">
          </div>
          <button type="submit" class="btn btn-primary btn-block">Apply colour</button>
        </form>

        <form class="tab-panel" role="tabpanel" data-panel="white" data-form="white" autocomplete="off" hidden>
          <div class="field">
            <label class="field-label" for="${p}-kelvin">Colour temperature (2700–6500 K)</label>
            <div class="range-field">
              <div class="range-head">
                <span class="field-label">Kelvin</span>
                <output for="${p}-kelvin" data-output="kelvin">4000 K</output>
              </div>
              <input id="${p}-kelvin" type="range" min="2700" max="6500" step="10" value="4000" data-input="kelvin" aria-label="Colour temperature in kelvin, 2700 to 6500">
              <div class="kelvin-preview" data-field="kelvin-preview" aria-live="polite"></div>
              <p class="hint">2700 K is warm; 6500 K is cool daylight. Mapping is the bulb's nominal linear scale.</p>
            </div>
            <p class="hint">2700 K is warm; 6500 K is cool daylight. Mapping is the bulb's nominal linear scale.</p>
          </div>
          <div class="range-field">
            <div class="range-head">
              <label for="${p}-white-brightness">Brightness</label>
              <output for="${p}-white-brightness" data-output="white-brightness">100%</output>
            </div>
            <input id="${p}-white-brightness" type="range" min="1" max="100" step="1" value="100" data-input="white-brightness" aria-label="White brightness, 1 to 100 percent">
          </div>
          <button type="submit" class="btn btn-primary btn-block">Apply white</button>
        </form>

        <form class="tab-panel" role="tabpanel" data-panel="brightness" data-form="brightness" autocomplete="off" hidden>
          <div class="field">
            <label class="field-label" for="${p}-brightness-level">Brightness (1–100%)</label>
            <div class="range-field">
              <div class="range-head">
                <span class="field-label">Level</span>
                <output for="${p}-brightness-level" data-output="brightness-level">100%</output>
              </div>
              <input id="${p}-brightness-level" type="range" min="1" max="100" step="1" value="100" data-input="brightness-level" aria-label="Brightness level, 1 to 100 percent">
            </div>
            <p class="hint">Adjusts the current mode only: RGB scales the current colour, white scales WW/CW. It does not change colour temperature.</p>
          </div>
          <button type="submit" class="btn btn-primary btn-block">Apply brightness</button>
        </form>

        <form class="tab-panel" role="tabpanel" data-panel="effect" data-form="effect" autocomplete="off" hidden>
          <div class="field">
            <label class="field-label" for="${p}-effect-name">Effect</label>
            <select class="text-input select-input" id="${p}-effect-name" data-input="effect-name" aria-label="Effect"></select>
            <p class="hint">Built-in patterns run in the bulb. Apply colour or white to stop an effect.</p>
          </div>
          <div class="range-field">
            <div class="range-head">
              <label for="${p}-effect-speed">Speed</label>
              <output for="${p}-effect-speed" data-output="effect-speed">80</output>
            </div>
            <input id="${p}-effect-speed" type="range" min="0" max="100" step="1" value="80" data-input="effect-speed" aria-label="Effect speed, 0 fastest to 100 slowest">
            <p class="hint">0 is fastest; 100 is slowest (the bulb's speed scale is inverted).</p>
          </div>
          <div class="action-grid">
            <button type="submit" class="btn btn-primary">Start effect</button>
            <button type="button" class="btn btn-soft" data-action="stop-effect" disabled>Stop effect</button>
          </div>
          <p class="hint">Stop effect sends white (4000 K, 100%). If the first stop is ignored, press it again — writes are not acknowledged.</p>
        </form>

        <details class="protocol">
          <summary>Protocol details</summary>
          <div class="raw-grid">
            <div>
              <span class="raw-label">Raw state (14 bytes)</span>
              <code class="raw" data-field="raw">—</code>
            </div>
            <div>
              <span class="raw-label">Mode bytes</span>
              <code class="raw" data-field="mode-bytes">—</code>
            </div>
          </div>
        </details>
      </article>
    `;
  }

  function populateEffectOptions(card) {
    const select = card.__refs && card.__refs.effectName;
    if (!select) return;
    select.replaceChildren();
    const effects = state.meta && Array.isArray(state.meta.effects) ? state.meta.effects : [];
    if (effects.length === 0) {
      select.add(new Option('No effects available', ''));
      return;
    }
    for (const effect of effects) {
      if (!effect || typeof effect.name !== 'string') continue;
      const id = Number(effect.id);
      const label = Number.isFinite(id)
        ? `${effect.name} (0x${id.toString(16).padStart(2, '0')})`
        : effect.name;
      select.add(new Option(label, effect.name));
    }
  }

  function ensureCard(record) {
    let card = state.cards.get(record.host);
    if (card) return card;
    const wrapper = document.createElement('div');
    wrapper.innerHTML = cardTemplate(record.host).trim();
    card = wrapper.firstElementChild;
    card.__refs = {};
    for (const field of card.querySelectorAll('[data-field]')) {
      card.__refs[field.dataset.field] = field;
    }
    for (const input of card.querySelectorAll('[data-input]')) {
      card.__refs[input.dataset.input.replace(/-([a-z])/g, (_, letter) => letter.toUpperCase())] = input;
    }
    card.__refs.outputs = {};
    for (const output of card.querySelectorAll('[data-output]')) {
      card.__refs.outputs[output.dataset.output] = output;
    }
    card.__refs.tabs = [...card.querySelectorAll('[data-tab]')];
    card.__refs.panels = [...card.querySelectorAll('[data-panel]')];
    populateEffectOptions(card);
    state.cards.set(record.host, card);
    els.bulbs.appendChild(card);
    applyTab(card, record.activeTab);
    updateRangeOutputs(card);
    return card;
  }

  function applyTab(card, requestedTab) {
    const tab = ALLOWED_TABS.has(requestedTab) ? requestedTab : 'color';
    for (const button of card.querySelectorAll('.tab')) {
      const active = button.dataset.tab === tab;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-selected', String(active));
      button.tabIndex = active ? 0 : -1;
    }
    for (const panel of card.querySelectorAll('.tab-panel')) {
      panel.hidden = panel.dataset.panel !== tab;
    }
  }

  function updateRangeOutputs(card) {
    const refs = card.__refs;
    if (!refs) return;
    const mapping = [
      ['color-brightness', refs.colorBrightness, (value) => `${value}%`],
      ['kelvin', refs.kelvin, (value) => `${value} K`],
      ['white-brightness', refs.whiteBrightness, (value) => `${value}%`],
      ['brightness-level', refs.brightnessLevel, (value) => `${value}%`],
      ['effect-speed', refs.effectSpeed, (value) => `${value}`],
    ];
    for (const [key, input, format] of mapping) {
      if (!input || !refs.outputs[key]) continue;
      const value = numberValue(input, 0);
      refs.outputs[key].textContent = format(value);
    }

    // Live colour-temperature swatch under the white slider.
    const previewHost = refs.kelvinPreview;
    if (previewHost) {
      previewHost.replaceChildren();
      if (refs.kelvin) previewHost.appendChild(kelvinPreview(refs.kelvin.value, refs.kelvin.disabled));
    }
  }

  function setCardAvailability(card, record) {
    if (!card || !card.__refs) return;
    const locked = Boolean(record.pending || record.error || !record.state);
    for (const input of card.querySelectorAll('input, select')) input.disabled = locked;
    for (const button of card.querySelectorAll('button:not([data-tab])')) {
      button.disabled = locked;
    }
    const stop = card.querySelector('[data-action="stop-effect"]');
    if (stop) {
      // The stop button only makes sense while an effect is actually running.
      stop.disabled = locked || !(record.state && record.state.effect);
    }
  }

  function renderCard(record) {
    const card = ensureCard(record);
    const refs = card.__refs;
    const state = record.state;
    const on = Boolean(state && state.is_on && !record.error);
    card.classList.toggle('is-on', on);
    card.classList.toggle('is-off', !on);
    if (refs.dot) refs.dot.classList.toggle('on', on);

    const badge = refs.badge;
    if (badge) {
      badge.textContent = record.error ? 'Unreachable' : (state && state.is_on ? 'On' : 'Off');
      badge.className = `badge ${record.error ? 'badge-off' : (state && state.is_on ? 'badge-on' : 'badge-off')}`;
    }

    if (refs.meta) {
      if (state) {
        refs.meta.textContent = `MAC ${state.mac || 'unknown'} · model ${state.model || '?'}`;
      } else {
        refs.meta.textContent = record.error ? 'No live state' : 'Waiting for state…';
      }
    }

    const rawBytes = state && typeof state.raw === 'string' ? state.raw.split(/\s+/) : [];
    if (refs.power) refs.power.textContent = state ? (state.is_on ? 'On' : 'Off') : '—';
    if (refs['power-sub']) {
      refs['power-sub'].textContent = rawBytes[2] ? `reply byte 0x${rawBytes[2]}` : '—';
    }

    const mode = state && state.mode;
    const brightnessPercent = state && Number.isFinite(Number(state.brightness_percent))
      ? clamp(Math.round(Number(state.brightness_percent)), 0, 100)
      : 0;
    if (refs.swatch) {
      refs.swatch.style.background = mode === 'rgb' && Array.isArray(state.rgb)
        ? rgbToHex(state.rgb)
        : mode === 'white'
          ? kelvinTint(state.kelvin || 4000)
          : 'transparent';
      refs.swatch.style.opacity = on ? '1' : '0.55';
    }
    if (refs.light) {
      if (mode === 'rgb' && Array.isArray(state.rgb)) {
        refs.light.textContent = `RGB ${state.rgb[0]}, ${state.rgb[1]}, ${state.rgb[2]}`;
      } else if (mode === 'white') {
        refs.light.textContent = state.kelvin ? `White · ${state.kelvin} K` : 'White';
      } else {
        refs.light.textContent = mode || '—';
      }
    }
    if (refs['light-sub']) {
      if (mode === 'rgb' && Array.isArray(state.rgb)) {
        refs['light-sub'].textContent = `${rgbToHex(state.rgb)} · brightness ${brightnessPercent}%`;
      } else if (mode === 'white') {
        refs['light-sub'].textContent = `WW ${state.ww ?? '?'} / CW ${state.cw ?? '?'} · brightness ${brightnessPercent}%`;
      } else {
        refs['light-sub'].textContent = state ? `brightness ${brightnessPercent}%` : '—';
      }
    }
    if (refs['brightness-bar']) {
      refs['brightness-bar'].style.width = `${brightnessPercent}%`;
    }

    if (refs.effect) {
      if (state && state.effect && typeof state.effect === 'object') {
        refs.effect.textContent = state.effect.name || 'unknown';
        if (refs['effect-sub']) {
          const id = Number(state.effect.id);
          refs['effect-sub'].textContent = Number.isFinite(id)
            ? `pattern 0x${id.toString(16).padStart(2, '0')} · active`
            : 'effect active';
        }
      } else {
        refs.effect.textContent = 'None';
        if (refs['effect-sub']) refs['effect-sub'].textContent = 'static';
      }
    }

    if (refs.mode) {
      refs.mode.textContent = mode === 'rgb' ? 'RGB' : mode === 'white' ? 'White' : (mode || '—');
    }
    if (refs['mode-sub']) {
      refs['mode-sub'].textContent = state && state.mode_bytes ? `mode bytes ${state.mode_bytes}` : '—';
    }
    if (refs.raw) refs.raw.textContent = state && state.raw ? state.raw : '—';
    if (refs['mode-bytes']) refs['mode-bytes'].textContent = state && state.mode_bytes ? state.mode_bytes : '—';

    const cardError = refs['card-error'];
    if (cardError) {
      cardError.hidden = !record.error;
      cardError.textContent = record.error ? `Can't reach this bulb: ${record.error}` : '';
    }

    // Refresh form controls only when the user has not made unsaved edits.
    if (!record.dirty && state) {
      if (mode === 'rgb' && Array.isArray(state.rgb)) {
        const color = rgbToHex(state.rgb);
        if (refs.colorPicker) refs.colorPicker.value = color;
        if (refs.colorText) refs.colorText.value = color;
        if (refs.colorBrightness) {
          refs.colorBrightness.value = String(clamp(brightnessPercent || 1, 1, 100));
        }
      } else if (mode === 'white') {
        if (refs.kelvin && state.kelvin) {
          refs.kelvin.value = String(clamp(Math.round(Number(state.kelvin)), 2700, 6500));
        }
        if (refs.whiteBrightness) {
          refs.whiteBrightness.value = String(clamp(brightnessPercent || 1, 1, 100));
        }
      }
      if (refs.brightnessLevel) {
        refs.brightnessLevel.value = String(clamp(brightnessPercent || 1, 1, 100));
      }
      if (refs.effectName && state.effect && typeof state.effect === 'object' && state.effect.name) {
        const exists = [...refs.effectName.options].some((option) => option.value === state.effect.name);
        if (exists) refs.effectName.value = state.effect.name;
      }
      updateRangeOutputs(card);
    }

    applyTab(card, record.activeTab);
    setCardAvailability(card, record);
  }

  // ------------------------------------------------------------------ //
  // Commands
  // ------------------------------------------------------------------ //

  async function runHostAction(host, command, params, label) {
    const record = state.records.get(host);
    if (!record || record.pending) return;
    record.pending = true;
    updateGlobalControls();
    renderCard(record);

    let failure = null;
    try {
      const data = await postAction({ command, hosts: [host], params });
      if (!data.ok) {
        const failed = Array.isArray(data.results) ? data.results.find((result) => !result.ok) : null;
        failure = (failed && failed.error) || 'The bulb rejected the command.';
      }
    } catch (error) {
      failure = error.message;
    }

    if (failure) toast(failure, 'error');
    else toast(`Sent ${label} to ${host}. Refreshing state…`, 'success');

    // Writes are unacknowledged; read back after the bulb's fade window.
    await sleep(failure ? 400 : SETTLE_MS);
    try {
      record.dirty = false;
      await refreshHosts([host], { resetDirty: true });
      hideBanner();
    } catch (error) {
      toast(`Could not refresh ${host}: ${error.message}`, 'error');
    } finally {
      record.pending = false;
      renderCard(record);
      updateGlobalControls();
    }
  }

  async function stopEffect(host) {
    const record = state.records.get(host);
    if (!record || record.pending || !record.state || !record.state.effect) return;
    await runHostAction(host, 'white', { kelvin: 4000, brightness: 100 }, 'white (stop effect)');
    if (record.state && record.state.effect) {
      toast('The bulb still reports an effect — press “Stop effect” again or apply a colour.', 'error');
    }
  }

  async function runGlobal(command) {
    if (state.busy.size > 0 || anyPending()) return;
    const hosts = [...state.records.keys()];
    if (hosts.length === 0) {
      toast('No bulbs yet — scan first.', 'error');
      return;
    }
    state.busy.add('global');
    updateGlobalControls();
    try {
      let failure = null;
      try {
        const data = await postAction({ command, hosts });
        if (!data.ok) {
          const failed = Array.isArray(data.results) ? data.results.filter((result) => !result.ok) : [];
          failure = failed.length
            ? `${failed.length} bulb${failed.length === 1 ? '' : 's'} failed: ${failed[0].error}`
            : 'The command failed.';
        }
      } catch (error) {
        failure = error.message;
      }
      if (failure) toast(failure, 'error');
      else toast(`Sent ${command} to ${hosts.length} bulb${hosts.length === 1 ? '' : 's'}. Refreshing state…`, 'success');

      await sleep(failure ? 400 : SETTLE_MS);
      for (const record of state.records.values()) record.dirty = false;
      try {
        await refreshHosts(hosts, { resetDirty: true });
        hideBanner();
      } catch (error) {
        toast(`Could not refresh bulbs: ${error.message}`, 'error');
      }
    } finally {
      state.busy.delete('global');
      updateGlobalControls();
    }
  }

  // ------------------------------------------------------------------ //
  // User input handlers
  // ------------------------------------------------------------------ //

  function handleCardClick(event) {
    const button = event.target.closest('button');
    if (!button) return;
    const card = button.closest('.bulb-card');
    if (!card) return;
    const record = state.records.get(card.dataset.host);
    if (!record) return;

    if (button.dataset.tab) {
      record.activeTab = button.dataset.tab;
      applyTab(card, record.activeTab);
      return;
    }

    const action = button.dataset.action;
    if (action === 'on' || action === 'off' || action === 'toggle') {
      runHostAction(record.host, action, {}, action.toUpperCase());
    } else if (action === 'stop-effect') {
      stopEffect(record.host);
    }
  }

  function submitCardForm(card, form) {
    const record = state.records.get(card.dataset.host);
    if (!record || record.pending || record.error || !record.state) return;
    const refs = card.__refs;
    const formName = form.dataset.form;
    let command;
    let params;
    let label;

    if (formName === 'color') {
      const color = (refs.colorText && refs.colorText.value.trim()) || (refs.colorPicker && refs.colorPicker.value);
      if (!color) {
        toast('Pick a colour or enter a hex value/name.', 'error');
        return;
      }
      command = 'color';
      params = { color, brightness: numberValue(refs.colorBrightness, 100) };
      label = 'colour';
    } else if (formName === 'white') {
      command = 'white';
      params = {
        kelvin: numberValue(refs.kelvin, 4000),
        brightness: numberValue(refs.whiteBrightness, 100),
      };
      label = 'white';
    } else if (formName === 'brightness') {
      command = 'brightness';
      params = { level: numberValue(refs.brightnessLevel, 100) };
      label = 'brightness';
    } else if (formName === 'effect') {
      const name = refs.effectName && refs.effectName.value;
      if (!name) {
        toast('No effect is available.', 'error');
        return;
      }
      command = 'effect';
      params = { name, speed: numberValue(refs.effectSpeed, 80) };
      label = `effect ${name}`;
    } else {
      return;
    }
    runHostAction(record.host, command, params, label);
  }

  function handleFormSubmit(event) {
    const form = event.target.closest('form[data-form]');
    if (!form) return;
    event.preventDefault();
    const card = form.closest('.bulb-card');
    if (card) submitCardForm(card, form);
  }

  function handleFieldEvent(event) {
    const target = event.target;
    if (!target || !target.closest) return;
    if (!target.matches('input, select, textarea')) return;
    const card = target.closest('.bulb-card');
    if (!card) return;
    const record = state.records.get(card.dataset.host);
    if (!record) return;
    const refs = card.__refs;

    if (target === refs.colorPicker && refs.colorText) {
      refs.colorText.value = target.value;
    } else if (target === refs.colorText) {
      const value = target.value.trim();
      if (/^#[0-9a-f]{6}$/i.test(value) && refs.colorPicker) refs.colorPicker.value = value;
    }

    if (target === refs.colorText) {
      const value = target.value.trim();
      if (/^#[0-9a-f]{6}$/i.test(value) && refs.colorPicker) refs.colorPicker.value = value;
    }

    if (target.closest('.tab-panel')) record.dirty = true;
    if (target.dataset.input === 'kelvin') record.dirty = true;
    updateRangeOutputs(card);
  }

  // ------------------------------------------------------------------ //
  // Scan / refresh / polling
  // ------------------------------------------------------------------ //

  async function initialLoad() {
    if (state.busy.size > 0) return;
    state.busy.add('load');
    setLoading(true, 'Scanning the LAN…');
    updateGlobalControls();
    hideBanner();
    try {
      const [meta, status] = await Promise.all([api('/api/meta'), api('/api/status')]);
      state.meta = meta;
      applyStatus(status, { replace: true, resetDirty: true });
    } catch (error) {
      showBanner(error.message);
    } finally {
      state.busy.delete('load');
      setLoading(false);
      updateGlobalControls();
    }
  }

  async function scan(subnet) {
    if (state.busy.size > 0 || anyPending()) return;
    const trimmed = (subnet || '').trim();
    state.busy.add('scan');
    setLoading(true, 'Scanning the LAN…');
    updateGlobalControls();
    hideBanner();
    try {
      const query = trimmed ? `?subnet=${encodeURIComponent(trimmed)}` : '';
      const status = await api(`/api/status${query}`);
      applyStatus(status, { replace: true, resetDirty: true });
      if (Array.isArray(status.bulbs) && status.bulbs.length > 0) {
        toast(`Found ${status.bulbs.length} bulb${status.bulbs.length === 1 ? '' : 's'}.`, 'success');
      }
    } catch (error) {
      showBanner(error.message);
    } finally {
      state.busy.delete('scan');
      setLoading(false);
      updateGlobalControls();
    }
  }

  async function refreshAll() {
    if (state.busy.size > 0 || anyPending()) return;
    if (state.records.size === 0) {
      await initialLoad();
      return;
    }
    const hosts = [...state.records.keys()];
    state.busy.add('refresh');
    setLoading(true, 'Refreshing bulbs…');
    updateGlobalControls();
    hideBanner();
    try {
      const query = encodeURIComponent(hosts.join(','));
      const status = await api(`/api/status?hosts=${query}`);
      applyStatus(status, { replace: false });
    } catch (error) {
      showBanner(error.message);
    } finally {
      state.busy.delete('refresh');
      setLoading(false);
      updateGlobalControls();
    }
  }

  function startPolling() {
    if (state.pollTimer) clearInterval(state.pollTimer);
    let polling = false;
    state.pollTimer = setInterval(async () => {
      if (polling || document.hidden || state.busy.size > 0 || state.records.size === 0 || anyPending()) return;
      polling = true;
      try {
        const hosts = [...state.records.keys()];
        await refreshHosts(hosts, { resetDirty: false });
        hideBanner();
      } catch (error) {
        showBanner(`Lost connection to the web app: ${error.message}`);
      } finally {
        polling = false;
      }
    }, POLL_MS);
  }

  // ------------------------------------------------------------------ //
  // Wiring
  // ------------------------------------------------------------------ //

  function cacheElements() {
    els.allOn = document.getElementById('all-on');
    els.allOff = document.getElementById('all-off');
    els.refresh = document.getElementById('refresh');
    els.scanForm = document.getElementById('scan-form');
    els.subnet = document.getElementById('subnet');
    els.scanButton = els.scanForm ? els.scanForm.querySelector('button[type="submit"]') : null;
    els.summary = document.getElementById('summary');
    els.bulbs = document.getElementById('bulbs');
    els.empty = document.getElementById('empty');
    els.banner = document.getElementById('banner');
    els.toast = document.getElementById('toast');
  }

  function wireEvents() {
    if (els.allOn) els.allOn.addEventListener('click', () => runGlobal('on'));
    if (els.allOff) els.allOff.addEventListener('click', () => runGlobal('off'));
    if (els.refresh) els.refresh.addEventListener('click', refreshAll);

    if (els.scanForm) {
      els.scanForm.addEventListener('submit', (event) => {
        event.preventDefault();
        scan(els.subnet ? els.subnet.value : '');
      });
    }

    if (els.bulbs) {
      els.bulbs.addEventListener('click', handleCardClick);
      els.bulbs.addEventListener('submit', handleFormSubmit);
      els.bulbs.addEventListener('input', handleFieldEvent);
      els.bulbs.addEventListener('change', handleFieldEvent);
    }
  }

  function boot() {
    cacheElements();
    wireEvents();
    updateSummary();
    updateEmpty();
    updateGlobalControls();
    startPolling();
    initialLoad();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
