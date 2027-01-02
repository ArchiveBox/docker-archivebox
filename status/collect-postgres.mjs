import {readFileSync, renameSync, writeFileSync} from 'node:fs';

// Gatus graphs HTTP duration. Draw the measured values once per collection so
// the dashboard and endpoint pages can share them without a custom Gatus build.
const samples = readFileSync('data/postgres.jsonl', 'utf8').trim().split('\n').map(JSON.parse);
const first = samples[0].updated_at;
const last = samples.at(-1).updated_at;
const time = timestamp => new Date(timestamp * 1000).toISOString().slice(5, 16).replace('T', ' ');
const bytes = n => n < 1024 ? n + ' B' : n < 1048576 ? +(n / 1024).toFixed(1) + ' KiB' : +(n / 1048576).toFixed(1) + ' MiB';

function chart(name, values, threshold, format, label) {
  const latest = values.at(-1);
  const peak = Math.max(...values.filter(Number.isFinite));
  const top = Math.max(peak, threshold * 1.25);
  const y = n => +(100 - 100 * n / top).toFixed(2);
  const color = latest == null || latest >= threshold ? '#e06447' : '#169e87';
  // Space samples by elapsed time. Break the line across failed or missed
  // readings, including a stopped collector. Round caps show isolated samples.
  let path = '';
  for (const [i, value] of values.entries()) {
    if (value == null) continue;
    const t = samples[i].updated_at;
    const gap = values[i-1] == null || t - samples[i-1].updated_at > 100;
    const x = last === first ? 1000 : Math.round(1000 * (t - first) / (last - first));
    path += (gap ? 'M' : 'L') + x + ' ' + y(value) + (gap ? 'h0' : '');
  }
  // Stretch only the plot. Axis labels stay legible on narrow mobile cards.
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="100%" height="160">
  <style>
    text {font:12px system-ui;fill:#52657c}
    .value {font-weight:650;font-size:16px;fill:#142438}
    @media(prefers-color-scheme:dark){text{fill:#a5b4ca}.value{fill:#f1f5fa}}
  </style>
  <text x="0" y="18" class="value">${latest == null ? 'Unknown' : label}</text>
  <text x="100%" y="18" text-anchor="end">Peak ${Number.isFinite(peak) ? format(peak) : '—'}</text>
  <text y="40">${threshold ? 'Warning at ' + format(threshold) : ''}</text>
  <svg y="45" height="84" width="100%" viewBox="0 0 1000 100" preserveAspectRatio="none" overflow="visible">
    <path d="M0 100H1000 M0 50H1000" stroke="#8795ab" opacity=".35" vector-effect="non-scaling-stroke"/>
    ${threshold ? `<path d="M0 ${y(threshold)}H1000" stroke="#d99432" stroke-dasharray="4 4" vector-effect="non-scaling-stroke"/>` : ''}
    <path d="${path}" stroke="${color}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" fill="none" vector-effect="non-scaling-stroke"/>
  </svg>
  <text y="150">${time(first)}</text>
  <text x="100%" y="150" text-anchor="end">${time(last)} UTC</text>
</svg>`;
  const file = `../hub/data/public/gatus/${name}.svg`;
  writeFileSync(file + '.tmp', svg, {mode:0o644});
  renameSync(file + '.tmp', file);
}

const usage = samples.at(-1).connections;
const limit = samples.findLast(s => s.connections)?.connections.limit;
chart('connections', samples.map(s => s.connections?.used), Math.ceil(limit * .8), String,
  usage && `${usage.used} / ${limit} · ${usage.percent}%`);
chart('replication-lag', samples.map(s => s.max_lag_bytes), 16 * 1048576, bytes, 'Max ' + bytes(samples.at(-1).max_lag_bytes));
