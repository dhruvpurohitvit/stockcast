import { buildFlow, buildTerrain } from './scene.js';

const $ = (id) => document.getElementById(id);
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const BAKED = window.STOCKCAST; // recorded runs, for the page on the web with no server
const still = matchMedia('(prefers-reduced-motion: reduce)').matches;
const wait = (ms) => new Promise((done) => setTimeout(done, ms));
// Names come from files people upload, so they are never trusted as HTML.
const safe = (t) => String(t ?? '').replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const n = (v, digits = 0) => Number(v).toLocaleString('en-AU', { maximumFractionDigits: digits });
const signed = (v, digits = 0) => (v > 0 ? '+' : '') + n(v, digits);
const nameOf = (s) => (s.category === 'All' ? s.region : `${s.region}: ${s.category}`);
const fill = (table, rows) => { table.tBodies[0].innerHTML = rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join('')}</tr>`).join(''); };
const sum = (list) => list.reduce((a, b) => a + b, 0);

let D = null; // the dataset on screen
let live = false;
let byId = new Map(); // finds a market by id in one step
let flow = null;
let terrain = null;
let selected = 0;
let running = false;

async function api(path, options = {}) {
  const body = options.json ? { body: JSON.stringify(options.json), headers: { 'Content-Type': 'application/json' } } : {};
  const response = await fetch(`api/${path}`, { ...options, ...body });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `The server answered ${response.status}.`);
  return data;
}

const amount = (v) => {
  const { prefix, scale, unit } = D.dataset;
  const value = v * scale;
  return prefix + n(value, value < 100 ? 1 : 0) + (prefix ? '' : ` ${unit}`);
};
const start = () => { const [y, m] = D.first_month.split('-').map(Number); return y * 12 + m - 1; };
const monthName = (at) => `${MONTHS[at % 12]} ${Math.floor(at / 12)}`;

// ---------- Steps ----------

const STEPS = [
  { name: 'Source', color: '#0f6b76', count: 'pages', unit: 'pages' },
  { name: 'Bronze', color: '#a4622f', count: 'bronze', unit: 'rows' },
  { name: 'Silver', color: '#8695a0', count: 'silver', unit: 'rows' },
  { name: 'Quarantine', color: '#b03a2e', count: 'quarantine', unit: 'rows' },
  { name: 'Gold', color: '#b98a1c', count: 'gold', unit: 'facts' },
  { name: 'Forecast', color: '#d17a2c', count: 'forecast', unit: 'rows' },
];
const lines = (o) => Object.entries(o ?? {}).filter(([, v]) => v !== null).map(([k, v]) => `${k}: ${v}`).join('\n');

function stepText(i) {
  const s = D.story;
  const t = D.totals;
  const files = D.dataset.kind === 'files';
  const versions = (s.bronze ?? []).map(lines).join('\n\n');
  const loaded = D.events.filter((e) => e.kind === 'file').map((e) => `${e.name}: ${n(e.rows)} rows`).join('\n');
  return [
    {
      what: files ? 'Every file is kept exactly as it was sent, then read into plain text cells.'
        : `Requests that fail are tried again. This data took ${t.retries} retries and lost no rows.`,
      input: files ? loaded || 'No new files in the last run' : 'GET /records?after=0&limit=1000',
      output: files ? 'date, amount, region, category' : 'HTTP 200, 1,000 rows\nor HTTP 429, 500 or 503',
      why: files ? ['Each file is stored under a hash of its content, so sending one twice cannot count its sales twice.',
        'Column meanings are worked out from the headers and the values. Every file may use its own.',
        'In a scan, a number that is hard to read is rejected. A wrong figure is worse than a missing one.']
        : ['Waits grow after each failure and are random, so many clients do not retry at the same moment.',
          'Each page asks for rows after the last id seen. Page 60 costs the same as page 1.',
          'Pages arrive one at a time, so memory holds one page and not the whole history.'],
    },
    {
      what: s.bronze?.length > 1 ? 'Every version is kept as it arrived. This figure was published once, then corrected.' : 'Every row is kept as it arrived, before any checks.',
      input: versions, output: 'Stored unchanged, as text',
      why: ['The page and the bookmark are saved together. After a crash, the next run continues from the last full page.',
        'Raw text is stored, so an unexpected field cannot stop the load.'],
    },
    {
      what: 'Rows are checked, typed and reduced to one current value for each market and month.',
      input: versions, output: lines(s.silver?.[0]),
      why: ['Market and month form the key, so running the step twice cannot create a duplicate.',
        'A higher record id wins, so an old copy arriving late cannot undo a correction.'],
    },
    {
      what: t.quarantine ? 'Rows that break a rule are set aside with a reason. Nothing is silently deleted.' : 'No row broke a rule in this data.',
      input: D.rejected.slice(0, 5).map((r) => `${r.month || '(no date)'}, ${r.amount ?? '(no amount)'}${r.origin ? `\n  ${r.origin}` : ''}`).join('\n') || 'Nothing',
      output: D.reasons.map((r) => `${r.reason}: ${r.rows}`).join('\n') || 'Nothing',
      why: ['The first matching rule wins, so every rejected row has exactly one reason.',
        files ? 'The file and row number are kept, so someone can fix the original.' : 'The original stays in bronze and can be checked at any time.'],
    },
    {
      what: 'The data becomes a star: one table of numbers, linked to one table of markets and one of months.',
      input: lines(s.silver?.[0]), output: lines(s.gold?.[0]),
      why: ['Long names are stored once. The fact table holds small whole-number keys, which saves space.',
        'Four checks run before the new version goes live. If one fails, the old version stays.'],
    },
    {
      what: `Several models were tested on this dataset's own past. The best was ${modelName(D.metrics.chosen_on_validation)}.`,
      input: `Monthly history for ${D.series.length} markets`,
      output: (s.forecast ?? []).map((r) => `${r.month}: ${n(r.forecast, 1)}  (${n(r.low, 1)} to ${n(r.high, 1)})`).join('\n'),
      why: ['Models are picked on earlier years and scored on later ones, so the score is not flattering itself.',
        'The tree model predicts growth and not the amount, because trees cannot predict above what they have seen.'],
    },
  ][i];
}
const modelName = (m) => ({
  ets_lightgbm_average: 'the average of ETS and LightGBM', ets: 'exponential smoothing (ETS)', lightgbm: 'LightGBM',
  seasonal_naive: 'the same month last year', seasonal_naive_growth: 'last year scaled by growth',
}[m] ?? m);

function selectStep(i) {
  selected = i;
  const s = stepText(i);
  $('detail').innerHTML = `<h2>${STEPS[i].name}</h2><p>${safe(s.what)}</p>
    <h3>In</h3><pre>${safe(s.input)}</pre><h3>Out</h3><pre>${safe(s.output)}</pre>
    <h3>Why it is built this way</h3><ul>${s.why.map((w) => `<li>${w}</li>`).join('')}</ul>`;
  $('steps').querySelectorAll('button').forEach((b, k) => b.setAttribute('aria-current', k === i));
  flow?.highlight(i);
}

// ---------- Backend log ----------

const TASKS = { bronze: 1, silver: 2, gold: 4, model: 5, forecast: 5 };
const seconds = (e) => (e.seconds === undefined ? '' : `, ${e.seconds.toFixed(2)} s`);
const describe = {
  file: (e) => [`read ${e.name}`, `${n(e.rows)} rows`],
  page: (e) => [`page ${e.number}`, `saved ${n(e.rows)} rows, ${n(e.total)} so far`],
  retry: (e) => ['retry', `${e.problem} on page ${e.page}. Waiting ${e.wait} s, then trying again`],
  quarantine: (e) => ['set aside', `${n(e.rows)} rows: ${e.reason}`],
  check: (e) => ['check', `passed: ${e.name}`],
  backtest: (e) => ['test', `forecasting the 12 months after ${e.origin} as if they were unknown`],
  chosen: (e) => ['chosen', `${modelName(e.model)}, ${e.error}% error on validation years`],
  task: (e) => [e.task, {
    started: 'started', skipped: 'skipped, because an earlier step failed', failed: `failed: ${e.error}`,
    success: { bronze: `done, ${n(e.rows_in ?? 0)} new rows`, silver: `done, ${n(e.added ?? 0)} added, ${n(e.corrections ?? 0)} corrected, ${n(e.quarantined ?? 0)} set aside`,
      gold: `done, ${n(e.rows_out ?? 0)} facts for ${n(e.series ?? 0)} markets`, model: e.reused ? 'kept, because no new data arrived' : 'done',
      forecast: `done, ${n(e.markets ?? 0)} markets forecast, ${n(e.left_out ?? 0)} without enough history` }[e.task] + seconds(e),
  }[e.status]],
};

function write(e) {
  const [what, text] = describe[e.kind]?.(e) ?? [e.kind, ''];
  const row = document.createElement('div');
  row.className = `${e.kind} ${e.status === 'success' ? 'ok' : e.status ?? ''}`;
  row.innerHTML = `<time>${e.at.toFixed(1)} s</time><b></b><span></span>`;
  row.children[1].textContent = e.kind === 'file' ? 'file' : what;
  row.children[2].textContent = e.kind === 'file' ? `${what}, ${text}` : text;
  const log = $('log');
  const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 40; // do not fight a reader who scrolled up
  log.append(row);
  if (atEnd) log.scrollTop = log.scrollHeight;
}

function react(e) {
  write(e);
  if (e.kind === 'task' && e.status === 'started' && TASKS[e.task]) {
    if (D && !D.empty) selectStep(TASKS[e.task]);
    const from = { silver: 1, gold: 2, model: 4, forecast: 4 }[e.task];
    if (from) flow?.send(from, TASKS[e.task], 16);
  }
  if (e.kind === 'page') flow?.send(0, 1);
  if (e.kind === 'file') flow?.send(0, 1, 6);
  if (e.kind === 'retry') flow?.send(0, 1, 1, { color: '#b03a2e', returns: true });
  if (e.kind === 'quarantine') flow?.send(2, 3, Math.min(e.rows, 5), { color: '#b03a2e' });
}

async function run() {
  if (running) return;
  running = true;
  $('play').disabled = $('dataset').disabled = true;
  $('log').replaceChildren();
  $('log-state').textContent = live ? 'live' : 'replaying a recorded run';
  try {
    if (live) {
      const id = D.dataset.id;
      const { run_id: runId } = await api(`datasets/${id}/runs`, { method: 'POST' });
      let outcome = '';
      for (let after = 0, done = false; !done;) {
        const news = await api(`runs/${runId}?after=${after}`);
        news.events.forEach(react);
        after += news.events.length;
        done = news.done;
        if (done) outcome = news.ok ? 'finished' : `stopped${D.empty ? '' : '. The last good forecast is still in place'}`;
        else await wait(300);
      }
      await open(id, true);
      $('log-state').textContent = outcome;
    } else {
      let last = 0;
      for (const e of D.events) {
        if (!still) await wait(Math.min((e.at - last) * 1000, 450)); // long waits are shortened
        last = e.at;
        react(e);
      }
      $('log-state').textContent = 'finished';
    }
  } catch (error) {
    $('log-state').textContent = `could not finish: ${error.message}`;
  } finally {
    running = false;
    $('play').disabled = $('dataset').disabled = false;
  }
}

// ---------- Forecast ----------

function drawChart(s) {
  const past = s.history.slice(-60);
  const from = past.length;
  const count = from + 12;
  const max = Math.max(...past, ...s.high) * 1.05;
  const x = (i) => 74 + (i * 766) / (count - 1);
  const y = (v) => 356 - (v * 336) / max;
  const line = (points) => points.map((p, i) => `${i ? 'L' : 'M'}${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join('');
  const at = (list) => list.map((v, i) => [x(from + i), y(v)]);
  // A gap in the history starts a new line, so missing months are not drawn as zero.
  let path = '';
  past.forEach((v, i) => { if (v !== null) path += `${i && past[i - 1] !== null ? 'L' : 'M'}${x(i).toFixed(1)} ${y(v).toFixed(1)}`; });
  const last = [x(from - 1), y(past.at(-1))];
  let out = '';
  for (let i = 0; i <= 4; i++) {
    const v = (max * i) / 4;
    out += `<line x1="74" x2="840" y1="${y(v)}" y2="${y(v)}" stroke="#dfe6e5"/><text x="66" y="${y(v) + 4}" text-anchor="end">${n(v, v < 20 ? 1 : 0)}</text>`;
  }
  const first = start() + s.history.length - from;
  for (let k = 0; k < count; k++) if ((first + k) % 12 === 0) out += `<text x="${x(k)}" y="382" text-anchor="middle">${(first + k) / 12}</text>`;
  $('chart').innerHTML = `${out}<path d="${line([last, ...at(s.high), ...at(s.low).reverse()])}Z" fill="#d17a2c" opacity=".25"/>
    <path d="${path}" fill="none" stroke="#2c677c" stroke-width="2.5"/>
    <path d="${line([last, ...at(s.forecast)])}" fill="none" stroke="#b8621a" stroke-width="2.5" stroke-dasharray="7 4"/>`;
}

function showMarket() {
  const s = byId.get($('series').value);
  if (!s) return;
  const o = D.outlook.find((r) => r.series_id === s.id);
  const peak = s.forecast.indexOf(Math.max(...s.forecast));
  $('market-title').textContent = nameOf(s);
  $('market-facts').innerHTML = `<dt>Last 12 months</dt><dd>${safe(amount(o.last_12))}</dd>
    <dt>Next 12 months</dt><dd>${safe(amount(o.next_12))}</dd><dt>Expected change</dt><dd>${signed(o.change_pct, 1)}%</dd>
    <dt>Busiest month ahead</dt><dd>${monthName(start() + s.history.length + peak)}</dd>`;
  terrain?.show([...s.history.map((v) => v ?? 0), ...s.forecast], start(), s.history.length);
  drawChart(s);
}

// ---------- Planner: the same rule as planning.py ----------

function uplift(h, level) {
  const levels = D.metrics.error_levels;
  const errors = D.metrics.error_table[h];
  if (level <= levels[0]) return Math.exp(errors[0]);
  if (level >= levels.at(-1)) return Math.exp(errors.at(-1));
  const i = levels.findIndex((v) => v >= level);
  const t = (level - levels[i - 1]) / (levels[i] - levels[i - 1]);
  return Math.exp(errors[i - 1] + t * (errors[i] - errors[i - 1]));
}

function showPlan() {
  const s = byId.get($('plan-series').value);
  if (!s) return;
  if (!$('plan-form').checkValidity()) {
    $('plan-answer').textContent = 'Enter a share up to 100% and two costs above zero.';
    fill($('plan-table'), []);
    return;
  }
  const [share, short, over] = ['share', 'short', 'over'].map((id) => Number($(id).value));
  const level = short / (short + over);
  const mine = (v) => safe(amount((v * share) / 100));
  const commits = s.forecast.map((v, i) => v * uplift(i + 1, level));
  $('plan-answer').innerHTML = `Commit <b>${mine(sum(commits.slice(0, 3)))}</b> for the first 3 months. Expected demand is ${mine(sum(s.forecast.slice(0, 3)))}. Each month is set to cover demand about ${Math.round(Math.min(Math.max(level, 0.05), 0.95) * 100)}% of the time.`;
  fill($('plan-table'), s.forecast.map((v, i) => [monthName(start() + s.history.length + i), mine(v), `<b>${mine(commits[i])}</b>`, `${signed(100 * (commits[i] / v - 1), 1)}%`]));
}

// ---------- Explore ----------

const DIMENSIONS = { region: 'Region', category: 'Category', year: 'Year', quarter: 'Quarter', month: 'Month', month_of_year: 'Month of the year' };
const MEASURES = { total: 'Total', monthly_average: 'Monthly average', highest_month: 'Highest month' };

function askLocally(q) {
  const label = { region: (s) => s.region, category: (s) => s.category, year: (_, t) => Math.floor(t / 12),
    quarter: (_, t) => `${Math.floor(t / 12)} Q${Math.floor((t % 12) / 3) + 1}`,
    month: (_, t) => `${Math.floor(t / 12)}-${String((t % 12) + 1).padStart(2, '0')}`,
    month_of_year: (_, t) => `${String((t % 12) + 1).padStart(2, '0')} ${MONTHS[t % 12]}` };
  const groups = new Map();
  for (const s of D.series) {
    if (q.regions.length && !q.regions.includes(s.region)) continue;
    if (q.categories.length && !q.categories.includes(s.category)) continue;
    s.history.forEach((v, i) => {
      const t = start() + i;
      const year = Math.floor(t / 12);
      if (v === null || (q.first_year && year < q.first_year) || (q.last_year && year > q.last_year)) return;
      const key = q.group_by.map((g) => label[g](s, t));
      const id = key.join('\u0000');
      const g = groups.get(id) ?? groups.set(id, { key, total: 0, count: 0, top: 0 }).get(id);
      g.total += v; g.count += 1; g.top = Math.max(g.top, v);
    });
  }
  const value = { total: (g) => g.total, monthly_average: (g) => g.total / g.count, highest_month: (g) => g.top }[q.measure];
  const rows = [...groups.values()].map((g) => [...g.key, value(g)]);
  const last = q.group_by.length;
  const byName = !['region', 'category'].includes(q.group_by[0]);
  rows.sort((a, b) => (byName ? String(a[0]).localeCompare(String(b[0])) || String(a[1]).localeCompare(String(b[1])) : b[last] - a[last]));
  return { columns: [...q.group_by, q.measure], rows: rows.slice(0, 500) };
}

let asked = 0;
async function ask() {
  if (!D || D.empty) return;
  const mine = ++asked;
  const then = $('then').value;
  const q = {
    group_by: [$('group').value, ...(then && then !== $('group').value ? [then] : [])], measure: $('measure').value,
    regions: [$('only-region').value].filter(Boolean), categories: [$('only-category').value].filter(Boolean),
    first_year: Number($('from').value) || null, last_year: Number($('to').value) || null,
  };
  let result;
  try {
    result = live ? await api(`datasets/${D.dataset.id}/query`, { method: 'POST', json: q }) : askLocally(q);
  } catch (error) { $('ask-note').textContent = error.message; return; }
  if (mine !== asked) return; // a newer question has been asked since
  const at = result.columns.length - 1;
  const top = Math.max(...result.rows.map((r) => r[at]), 0) || 1;
  $('answer').tHead.innerHTML = `<tr>${result.columns.map((c) => `<th>${DIMENSIONS[c] ?? MEASURES[c]}</th>`).join('')}<th></th></tr>`;
  $('answer').tBodies[0].innerHTML = result.rows.map((r) => `<tr>${r.map((c, i) => `<td>${i === at ? n(c, 1) : safe(c)}</td>`).join('')}<td class="bar"><i style="width:${(100 * r[at]) / top}%"></i></td></tr>`).join('');
  $('ask-note').textContent = result.rows.length ? `${n(result.rows.length)} rows, in ${D.dataset.unit}.` : 'Nothing matches these choices.';
  $('sql').hidden = !live;
  $('sql').textContent = live ? `${result.sql}${result.values.length ? `\n\nvalues: ${JSON.stringify(result.values)}` : ''}` : '';
  $('sql-note').textContent = live
    ? 'The query is built from your choices each time. Only fixed column names can enter the SQL. Your values are sent separately, so they cannot change the query.'
    : 'This web demo answers from the last 12 years, inside your browser. In the installed app, each choice builds a new SQL query on the full history and shows it here.';
}

// ---------- Opening a dataset ----------

const options = (select, pairs) => select.replaceChildren(...pairs.map(([value, text]) => new Option(text, value)));

function show(data, keepLog) {
  D = data;
  document.body.classList.toggle('empty', Boolean(D.empty));
  $('about').textContent = D.empty ? `${D.dataset.about} This dataset has not been run yet. Select "Run the pipeline".` : D.dataset.about;
  if (!keepLog) { $('log').replaceChildren(); $('log-state').textContent = ''; }
  if (D.empty) { flow?.show({ pages: 0, rejected: 0, next: [] }); return; }
  D.events ??= [];
  byId = new Map(D.series.map((s) => [s.id, s]));
  $('steps').innerHTML = STEPS.map((s) => `<li><button style="--c:${s.color}"><b>${s.name}</b><span>${n(D.totals[s.count])} ${s.unit}</span></button></li>`).join('');
  $('steps').querySelectorAll('button').forEach((b, i) => { b.onclick = () => selectStep(i); });
  if (!keepLog) { D.events.forEach(write); $('log').scrollTop = 0; $('log-state').textContent = 'last run'; }

  const markets = [...D.series].sort((a, b) => nameOf(a).localeCompare(nameOf(b))).map((s) => [s.id, nameOf(s)]);
  for (const id of ['series', 'plan-series']) { options($(id), markets); $(id).value = D.story.series_id ?? markets[0][0]; }
  const m = D.metrics;
  const best = m.test[m.chosen_on_validation];
  const change = m.wape_reduction_pct;
  $('quality').textContent = `Tested on ${(m.test_years ?? ['later years']).join(', ')}. The model was chosen without seeing that data. Result: ${best.wape_pct.toFixed(1)}% error, ${Math.abs(change)}% ${change >= 0 ? 'less' : 'more'} than using the same month last year.`;
  $('outlook-note').textContent = `Next 12 months against the last 12, in ${D.dataset.unit}.${D.dataset.id === 'retail' ? ' Some markets contain others: food retailing includes supermarkets.' : ''}`;
  fill($('outlook'), D.outlook.slice(0, 8).map((r) => [safe(nameOf(r)), signed(r.change), signed(r.change_pct, 1)]));
  $('savings-note').textContent = 'Compared with ordering from last year\'s figures under the same rule. The costs are assumptions, so three cases are shown.';
  fill($('savings'), Object.values(m.planning).map((c) => [`${n(c.short_cost / c.over_cost)} : 1`, `${c.saving_pct}%`]));

  options($('group'), Object.entries(DIMENSIONS));
  options($('then'), [['', 'Nothing'], ...Object.entries(DIMENSIONS)]);
  options($('measure'), Object.entries(MEASURES));
  const unique = (key) => [...new Set(D.series.map((s) => s[key]))].sort().map((v) => [v, v]);
  options($('only-region'), [['', 'All'], ...unique('region')]);
  options($('only-category'), [['', 'All'], ...unique('category')]);
  $('from').value = $('to').value = '';

  const story = byId.get($('series').value);
  flow?.show({ pages: D.totals.pages, rejected: D.totals.quarantine, next: story.forecast });
  selectStep(selected);
  showMarket();
  showPlan();
  ask();
  $('footer').textContent = {
    retail: 'Real data: Australian Bureau of Statistics, catalogue 8501.0, ending December 2018. The API failures and bad rows were added on purpose.',
    medicine: 'Real data: Medicare Australia prescription counts, ending June 2008.',
    messy: 'Made-up data for a made-up distributor, so that the right answer is known.',
    nyc: 'Real data: NYC Open Data, 311 Service Requests.',
  }[D.dataset.id] ?? '';
}

let opened = 0;
async function open(id, keepLog = false) {
  const mine = ++opened;
  const data = live ? await api(`datasets/${id}`) : BAKED[id];
  if (mine !== opened) return; // another dataset was picked while this one was loading
  $('dataset').value = id;
  show(data, keepLog);
}

async function listDatasets() {
  const list = live ? await api('datasets') : Object.values(BAKED).map((d) => d.dataset);
  options($('dataset'), list.map((d) => [d.id, d.name]));
  return list;
}

// ---------- Adding files ----------

let created = null;
function resetUpload() { created = null; $('files').value = ''; $('upload-result').replaceChildren(); $('upload-go').textContent = 'Check files'; }
$('files').onchange = () => { $('upload-go').textContent = 'Check files'; };
$('add').onclick = () => { resetUpload(); $('upload').showModal(); };
$('upload-go').onclick = async () => {
  const say = (text, bad) => { const p = document.createElement('p'); p.className = bad ? 'bad' : ''; p.textContent = text; $('upload-result').append(p); };
  if (created?.ready && $('upload-go').textContent === 'Run the pipeline') {
    $('upload').close();
    await listDatasets();
    await open(created.id);
    run();
    return;
  }
  if (!$('files').files.length) { $('upload-result').replaceChildren(); say('Choose at least one file.', true); return; }
  $('upload-go').disabled = true;
  $('upload-result').replaceChildren();
  try {
    created ??= await api('datasets', { method: 'POST', json: { name: $('new-name').value || 'My shop', unit: $('new-unit').value || 'units' } });
    for (const file of $('files').files) {
      const form = new FormData();
      form.append('file', file);
      try {
        const r = await api(`datasets/${created.id}/files`, { method: 'POST', body: form });
        const c = r.columns;
        say(r.new ? `${r.name}: ${n(r.rows)} rows. Date is "${c.date}", amount is "${c.amount}", grouped by "${c.region}"${c.category ? ` and "${c.category}"` : ''}.` : `${r.name}: already added, so it will not be counted twice.`);
        created.ready = true;
      } catch (error) { say(error.message, true); }
    }
    if (created.ready) $('upload-go').textContent = 'Run the pipeline';
  } catch (error) { say(error.message, true); } finally { $('upload-go').disabled = false; }
};

// ---------- Tabs, 2D switch and start ----------

const tabs = [...document.querySelectorAll('[role=tab]')];
function openTab(tab) {
  for (const t of tabs) {
    const on = t === tab;
    t.setAttribute('aria-selected', on);
    t.tabIndex = on ? 0 : -1;
    $(t.getAttribute('aria-controls')).hidden = !on;
  }
}
tabs.forEach((t, i) => {
  t.onclick = () => openTab(t);
  t.onkeydown = (e) => {
    const move = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (!move) return;
    const next = tabs[(i + move + tabs.length) % tabs.length];
    openTab(next);
    next.focus();
  };
});

function set2D(name, on) {
  const button = document.querySelector(`[data-for=${name}]`);
  button.setAttribute('aria-pressed', on);
  button.textContent = on ? 'Show in 3D' : 'Show in 2D';
  $(`${name}-view`).hidden = on;
  if (name === 'market') $('chart').toggleAttribute('hidden', !on);
  else { $('steps').classList.toggle('large', on); document.querySelector('.hint').hidden = on; }
}
document.querySelectorAll('.dimension').forEach((b) => { b.onclick = () => set2D(b.dataset.for, b.getAttribute('aria-pressed') !== 'true'); });
$('play').onclick = run;
$('dataset').onchange = () => open($('dataset').value).catch((e) => { $('about').textContent = e.message; });
$('series').onchange = showMarket;
$('plan-form').oninput = showPlan;
$('ask-form').oninput = ask;
for (const id of ['plan-form', 'ask-form']) $(id).onsubmit = (e) => e.preventDefault();

try {
  flow = buildFlow($('flow-view'), STEPS, (i) => { if (!D.empty) selectStep(i); });
  terrain = buildTerrain($('market-view'), MONTHS, (m) => `${monthName(m.at)}: ${amount(m.value)}`);
} catch (error) {
  console.warn('3D is not available, showing 2D', error);
  for (const name of ['flow', 'market']) set2D(name, true);
  document.querySelectorAll('.dimension').forEach((b) => { b.hidden = true; });
}
openTab(tabs[0]);
(async () => {
  try { live = location.protocol !== 'file:' && Array.isArray(await api('datasets')); } catch { live = false; }
  document.querySelectorAll('.live-only').forEach((el) => { el.hidden = !live; });
  $('play').textContent = live ? 'Run the pipeline' : 'Replay the last run';
  const [first] = await listDatasets();
  await open(first.id);
})();
