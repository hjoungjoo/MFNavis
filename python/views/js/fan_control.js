(function () {
  window.pfInitFanControl = function () {
    const root = document.getElementById('fan-control');
    if (!root || root.dataset.bound) return;
    root.dataset.bound = 'true';
    const alive = window.pfPageAlive || (() => root.isConnected);
    const labels = JSON.parse(root.dataset.labels);
    const el = id => document.getElementById('fan-' + id);
    let initialized = false, defaults, current, busy = false, serial = 0;
    function fill(settings) {
      el('enabled').checked = settings.enabled;
      el('rpm').checked = settings.rpm_feedback;
      el('min').value = settings.min_pwm;
      el('start').value = settings.start_pwm;
      el('interval').value = settings.interval;
      settings.curve.forEach(([temp, pwm], i) => {
        el('temp-' + i).value = temp;
        el('pwm-' + i).value = pwm;
      });
    }
    function render(data) {
      defaults = data.defaults;
      current = data.settings;
      if (!initialized && current) { fill(current); initialized = true; }
      el('state').textContent = labels[data.service] || data.service;
      const value = (v, unit) => v === null ? '—' : v + unit;
      el('readings').textContent = `${labels.temperature}: ${value(data.temperature, ' °C')} · ` +
        `${labels.rpm}: ${value(data.rpm, ' RPM')} · ` +
        `${labels.output}: ${data.pwm === null ? '—' : Math.round(data.pwm / 255 * 100) + '% (' + data.pwm + '/255)'}`;
      el('fields').disabled = busy || !data.available || !current ||
        ['activating', 'deactivating'].includes(data.service);
      el('error').textContent = data.error || (!data.available ? labels.missing : '');
    }
    async function request(options) {
      const response = await fetch('/tools/api/fan', {cache: 'no-store', ...options});
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || response.statusText);
      return data;
    }
    async function poll() {
      if (!alive()) return;
      const number = ++serial;
      try {
        const data = await request();
        if (alive() && number === serial && !busy) render(data);
      } catch (_) {
        if (alive() && number === serial && !busy) {
          el('error').textContent = labels.error;
          el('fields').disabled = true;
        }
      } finally { if (alive()) setTimeout(poll, 5000); }
    }
    el('defaults').addEventListener('click', () => {
      if (defaults) { fill(defaults); el('message').textContent = labels.defaults; }
    });
    el('form').addEventListener('submit', async event => {
      event.preventDefault();
      if (busy || !current) return;
      const settings = {
        enabled: el('enabled').checked, rpm_feedback: el('rpm').checked,
        min_pwm: Number(el('min').value), start_pwm: Number(el('start').value),
        interval: Number(el('interval').value),
        curve: Array.from({length: 5}, (_, i) => [Number(el('temp-' + i).value), Number(el('pwm-' + i).value)])
      };
      const recalibrate = el('recalibrate').checked;
      if (settings.enabled && (recalibrate || settings.rpm_feedback !== current.rpm_feedback) &&
          !window.confirm(labels.confirm)) return;
      busy = true; ++serial;
      el('fields').disabled = true;
      el('error').textContent = ''; el('message').textContent = '';
      try {
        const data = await request({method: 'POST',
          headers: {'Content-Type': 'application/json', 'X-MFNavis-Request': 'fan-settings'},
          body: JSON.stringify({settings, recalibrate})});
        if (!alive()) return;
        busy = false; render(data);
        el('recalibrate').checked = false;
        el('message').textContent = labels.saved;
      } catch (error) {
        if (alive()) { el('error').textContent = error.message; el('fields').disabled = false; }
      } finally { busy = false; }
    });
    poll();
  };
  document.addEventListener('DOMContentLoaded', window.pfInitFanControl);
}());
