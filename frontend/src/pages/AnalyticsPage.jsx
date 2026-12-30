// Unlisted usage dashboard, linked only from the footer — see the README.

import { useState } from 'react';
import BarList from '../components/charts/BarList.jsx';
import StatTile from '../components/charts/StatTile.jsx';
import TimeSeries from '../components/charts/TimeSeries.jsx';
import { useAsync } from '../hooks/useAsync.js';
import { useDocumentTitle } from '../hooks/useDocumentTitle.js';
import { api } from '../lib/api.js';

const RANGES = [
  { key: '7d', label: '7 days' },
  { key: '14d', label: '14 days' },
  { key: '30d', label: '30 days' },
  { key: '90d', label: '90 days' },
];

// Chart intervals offered per range, default first. Mirrors INTERVALS in
// src/api/insights.py; the API rejects any other pairing.
const INTERVALS = {
  '7d': [
    { key: '6h', label: '6 hours' },
    { key: '1d', label: 'Daily' },
  ],
  '14d': [
    { key: '12h', label: '12 hours' },
    { key: '1d', label: 'Daily' },
  ],
  '30d': [
    { key: '1d', label: 'Daily' },
    { key: '1w', label: 'Weekly' },
  ],
  '90d': [
    { key: '1d', label: 'Daily' },
    { key: '1w', label: 'Weekly' },
  ],
};

const FILTER_LABELS = {
  q: 'Keyword',
  ttbId: 'TTB ID',
  brand: 'Brand',
  fanciful: 'Fanciful name',
  applicant: 'Applicant',
  business: 'Business',
  permit: 'Permit number',
  permitName: 'Permit name',
  permitState: 'Permit state',
  permitCity: 'Permit city',
  submitter: 'Submitter',
  varietal: 'Varietal',
  qualification: 'Qualification',
  labelText: 'Label text',
  commodity: 'Commodity',
  classType: 'Class/Type',
  source: 'Source',
  origin: 'Origin',
  status: 'Status',
  dateFrom: 'Date from',
  dateTo: 'Date to',
  appellation: 'Appellation',
  formula: 'Formula',
  submittedFrom: 'Submitted from',
  submittedTo: 'Submitted to',
};

const LATENCY_COLORS = [
  'var(--accent)',
  'var(--mint)',
  'var(--green)',
  'var(--gold-dark)',
  'var(--red)',
  'var(--base-dark)',
];

const num = (n) => Number(n || 0).toLocaleString();
const pct = (n) => `${Number(n || 0).toFixed(1)}%`;
const ms = (n) => `${Math.round(Number(n || 0))} ms`;

/* ---------- Card ---------- */
function Card({ title, actions, children }) {
  return (
    <section className="an-card panel">
      {actions ? (
        <div className="an-card-head">
          <h2>{title}</h2>
          {actions}
        </div>
      ) : (
        <h2>{title}</h2>
      )}
      {children}
    </section>
  );
}

function Seg({ label, options, value, onChange }) {
  return (
    <div className="seg" role="group" aria-label={label}>
      {options.map((o) => (
        <button
          key={o.key}
          type="button"
          className={value === o.key ? 'active' : ''}
          aria-pressed={value === o.key}
          onClick={() => onChange(o.key)}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

/* ---------- Latency table ---------- */
function LatencyTable({ rows }) {
  if (!rows || rows.length === 0) return <p className="muted an-note">No data for this range yet.</p>;
  return (
    <table className="an-table">
      <thead>
        <tr>
          <th>Endpoint</th>
          <th>Requests</th>
          <th>p50</th>
          <th>p95</th>
          <th>p99</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.endpoint}>
            <td title={r.endpoint}>{r.endpoint}</td>
            <td>{num(r.requests)}</td>
            <td>{ms(r.p50)}</td>
            <td>{ms(r.p95)}</td>
            <td>{ms(r.p99)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/* ---------- Latency card: table or per-endpoint series ---------- */
function LatencyCard({ rows, overTime, interval }) {
  const [view, setView] = useState('table');
  const [metric, setMetric] = useState('p95');
  const series = (overTime?.endpoints || []).map((endpoint, i) => ({
    key: endpoint,
    label: endpoint,
    color: LATENCY_COLORS[i % LATENCY_COLORS.length],
  }));

  return (
    <Card
      title="Response time by endpoint"
      actions={
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          {view === 'chart' ? (
            <Seg
              label="Percentile"
              value={metric}
              onChange={setMetric}
              options={[
                { key: 'p50', label: 'p50' },
                { key: 'p95', label: 'p95' },
              ]}
            />
          ) : null}
          <Seg
            label="View"
            value={view}
            onChange={setView}
            options={[
              { key: 'table', label: 'Table' },
              { key: 'chart', label: 'Over time' },
            ]}
          />
        </div>
      }
    >
      {view === 'table' ? (
        <LatencyTable rows={rows} />
      ) : (
        <TimeSeries
          interval={interval}
          label={`${metric} response time per endpoint over time, in milliseconds`}
          points={overTime?.[metric]}
          series={series}
          format={ms}
          toggleable
        />
      )}
    </Card>
  );
}

/* ---------- Recent keyword searches ---------- */
const WHEN = new Intl.DateTimeFormat(undefined, {
  month: 'short',
  day: 'numeric',
  hour: 'numeric',
  minute: '2-digit',
});

function searchHref(r) {
  const p = new URLSearchParams({ q: r.query, ...(r.filters || {}) });
  if (r.sort) p.set('sort', r.sort);
  return `/results?${p}`;
}

function describeFilters(r) {
  return Object.entries(r.filters || {})
    .map(([k, v]) => `${FILTER_LABELS[k] || k}: ${v}`)
    .join(' · ');
}

function RecentQueries({ rows }) {
  if (!rows || rows.length === 0) return <p className="muted an-note">No data for this range yet.</p>;
  return (
    <div className="an-scroll">
      <table className="an-table">
        <thead>
          <tr>
            <th>Keyword</th>
            <th>Results</th>
            <th>When</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => {
            const filters = describeFilters(r);
            return (
              <tr key={`${r.t}-${i}`}>
                <td title={filters ? `${r.query} — ${filters}` : r.query}>
                  <a href={searchHref(r)}>{r.query}</a>
                  {filters ? <div className="an-sub muted">{filters}</div> : null}
                </td>
              <td className={r.results === 0 ? 'an-zero' : undefined}>
                {r.results == null ? '—' : `${num(r.results)}${r.capped ? '+' : ''}`}
              </td>
              <td>{WHEN.format(new Date(r.t))}</td>
            </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/* ---------- Recent filter values ---------- */
function filterValueHref(r) {
  return `/results?${new URLSearchParams({ [r.filter]: r.value })}`;
}

function RecentFilterValues({ rows }) {
  if (!rows || rows.length === 0) return <p className="muted an-note">No data for this range yet.</p>;
  return (
    <div className="an-scroll">
      <table className="an-table">
        <thead>
          <tr>
            <th>Filter value</th>
            <th>Uses</th>
            <th title="Results of the most recent search that used this value, including any keyword or other filters it was combined with">
              Results
            </th>
            <th>Last used</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => {
            const label = FILTER_LABELS[r.filter] || r.filter;
            return (
              <tr key={`${r.filter}-${r.value}-${r.t}`}>
                <td title={`${label}: ${r.value}`}>
                  <a href={filterValueHref(r)}>{r.value}</a>
                  <div className="an-sub muted">{label}</div>
                </td>
                <td>{num(r.count)}</td>
                <td className={r.results === 0 ? 'an-zero' : undefined}>
                  {r.results == null ? '—' : `${num(r.results)}${r.capped ? '+' : ''}`}
                </td>
                <td>{WHEN.format(new Date(r.t))}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/* ---------- Recent artwork descriptions ---------- */
function describeHref(r) {
  const p = new URLSearchParams({ mode: 'describe', q: r.query });
  if (r.commodity) p.set('commodity', r.commodity);
  return `/results?${p}`;
}

function RecentDescriptions({ rows }) {
  if (!rows || rows.length === 0) return <p className="muted an-note">No data for this range yet.</p>;
  return (
    <div className="an-scroll">
      <table className="an-table">
        <thead>
          <tr>
            <th>Description</th>
            <th>Uses</th>
            <th>Results</th>
            <th>Last used</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={`${r.query}-${r.commodity || ''}-${r.t}`}>
              <td title={r.commodity ? `${r.query} — Commodity: ${r.commodity}` : r.query}>
                <a href={describeHref(r)}>{r.query}</a>
                {r.commodity ? <div className="an-sub muted">Commodity: {r.commodity}</div> : null}
              </td>
              <td>{num(r.count)}</td>
              <td className={r.results === 0 ? 'an-zero' : undefined}>
                {r.results == null ? '—' : num(r.results)}
              </td>
              <td>{WHEN.format(new Date(r.t))}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/* ---------- Top COLAs ---------- */
function TopColas({ rows }) {
  if (!rows || rows.length === 0) {
    return (
      <p className="muted an-note">
        No data for this range yet. Detail views only began recording which record was
        viewed in a recent release.
      </p>
    );
  }
  return (
    <table className="an-table">
      <thead>
        <tr>
          <th>Record</th>
          <th>Views</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.colaId}>
            <td>
              <a href={`/cola/${encodeURIComponent(r.colaId)}`}>{r.brandName || r.colaId}</a>
            </td>
            <td>{num(r.views)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/* ---------- Access token prompt ---------- */
const TOKEN_KEY = 'analyticsToken';

function readToken() {
  try {
    return sessionStorage.getItem(TOKEN_KEY) || '';
  } catch {
    return '';
  }
}

function saveToken(token) {
  try {
    if (token) sessionStorage.setItem(TOKEN_KEY, token);
    else sessionStorage.removeItem(TOKEN_KEY);
  } catch {
    /* storage blocked: token lives in state only */
  }
}

function TokenForm({ rejected, onSubmit }) {
  const [value, setValue] = useState('');
  return (
    <form
      className="empty panel"
      onSubmit={(e) => {
        e.preventDefault();
        if (value.trim()) onSubmit(value.trim());
      }}
    >
      <h2>Sign in to view usage data</h2>
      {rejected ? <p className="an-warn">That access token was not accepted.</p> : null}
      <div className="field" style={{ maxWidth: 420, margin: '16px auto', textAlign: 'left' }}>
        <label htmlFor="an-token">Access token</label>
        <div className="input-group">
          <input
            id="an-token"
            className="input"
            type="password"
            autoComplete="current-password"
            value={value}
            onChange={(e) => setValue(e.target.value)}
          />
          <button type="submit" className="btn">
            Continue
          </button>
        </div>
      </div>
    </form>
  );
}

/* ---------- Page ---------- */
export default function AnalyticsPage() {
  useDocumentTitle('Usage dashboard');
  const [range, setRange] = useState('30d');
  const [chosenInterval, setChosenInterval] = useState(null);
  const [token, setToken] = useState(readToken);
  // A choice the new range does not offer falls back to that range's default.
  const intervals = INTERVALS[range];
  const interval = intervals.some((i) => i.key === chosenInterval)
    ? chosenInterval
    : intervals[0].key;
  const { data, loading, error } = useAsync(
    (signal) => api.analyticsDashboard({ range, interval }, token, signal),
    [range, interval, token]
  );
  const unauthorized = error?.status === 401;

  const submitToken = (value) => {
    saveToken(value);
    setToken(value);
  };

  const totals = data?.totals;
  const panels = data?.panels || {};
  const missing = data?.unavailable || [];
  // Shown while ids are recorded, and afterwards for as long as the range
  // still holds some.
  const showVisitors = Boolean(data?.visitorIdsEnabled || totals?.visitors);

  return (
    <div className="wrap an-page">
      <div className="an-head">
        <div>
          <h1>Usage dashboard</h1>
          {!loading && !error && data?.generatedAt ? (
            <p className="an-asof">
              Data as of {new Date(data.generatedAt).toLocaleString()}
              {data.cached ? ' (cached)' : ''}
            </p>
          ) : null}
        </div>
        <div className="an-controls">
          <Seg label="Time range" options={RANGES} value={range} onChange={setRange} />
          <Seg
            label="Chart interval"
            options={intervals}
            value={interval}
            onChange={setChosenInterval}
          />
        </div>
      </div>

      {loading ? (
        <div className="an-tiles">
          {[0, 1, 2, 3, 4, 5].map((i) => (
            <div key={i} className="skel an-tile" style={{ height: 92 }} />
          ))}
        </div>
      ) : unauthorized ? (
        <TokenForm rejected={Boolean(token)} onSubmit={submitToken} />
      ) : error ? (
        <div className="empty panel">
          <h2>Usage data is unavailable</h2>
          <p className="muted">
            {error.status === 404
              ? 'The dashboard is not enabled for this deployment.'
              : 'The reporting service did not respond. Try again in a few minutes.'}
          </p>
        </div>
      ) : (
        <>
          {missing.length > 0 ? (
            <p className="an-warn">
              {missing.length} panel{missing.length === 1 ? '' : 's'} could not be loaded
              and {missing.length === 1 ? 'is' : 'are'} shown empty rather than as zero.
            </p>
          ) : null}

          <div className="an-tiles">
            <StatTile
              label="Searches"
              value={num(totals?.searches)}
              hint="First page of each search"
            />
            <StatTile
              label="Result pages"
              value={num(totals?.resultPages)}
              hint="Including later pages"
            />
            {showVisitors ? (
              <StatTile
                label="Visitors"
                value={num(totals?.visitors)}
                hint="Distinct browsers, not people"
              />
            ) : null}
            <StatTile label="Sessions" value={num(totals?.sessions)} />
            <StatTile label="Detail views" value={num(totals?.detailViews)} />
            <StatTile
              label="Zero-result rate"
              value={pct(totals?.zeroResultRate)}
              hint="Searches returning nothing"
            />
            <StatTile
              label="Failed requests"
              value={pct(totals?.failureRate)}
              hint="Not an uptime measure"
            />
            <StatTile label="Slowest p95" value={ms(totals?.p95Ms)} hint="Across endpoints" />
          </div>

          <div className="an-grid-2">
            <Card title="Activity over time">
              <TimeSeries
                interval={data.interval}
                label={`Searches, detail views, sessions${showVisitors ? ' and visitors' : ''} over time`}
                points={panels.usageOverTime}
                series={[
                  { key: 'searches', label: 'Searches', color: 'var(--accent)' },
                  { key: 'detailViews', label: 'Detail views', color: 'var(--mint)' },
                  { key: 'sessions', label: 'Sessions', color: 'var(--green)' },
                  ...(showVisitors
                    ? [{ key: 'visitors', label: 'Visitors', color: 'var(--gold-dark)' }]
                    : []),
                ]}
                toggleable
              />
            </Card>

            <Card title="Searches returning nothing">
              <TimeSeries
                interval={data.interval}
                label="Total searches versus zero-result searches"
                points={panels.zeroResultsOverTime}
                series={[
                  { key: 'searches', label: 'Searches', color: 'var(--accent)' },
                  { key: 'zero', label: 'Zero results', color: 'var(--red)' },
                ]}
              />
            </Card>

            <Card title="Most-used filters">
              <BarList
                items={panels.filterUsage}
                format={(k) => FILTER_LABELS[k] || k}
              />
            </Card>

            <Card title="How deep people page">
              <BarList
                items={panels.pagingDepth}
                color="var(--mint)"
                format={(p) => `Page ${p}`}
              />
            </Card>

            <Card title="Sort preference">
              <BarList items={panels.sortUsage} color="var(--mint)" />
            </Card>

            <Card title="Recent keyword searches">
              <RecentQueries rows={panels.recentQueries} />
            </Card>

            <Card title="Keyword searches with no results">
              <BarList items={panels.zeroResultQueries} color="var(--red)" />
            </Card>

            <Card title="Recent filter values">
              <RecentFilterValues rows={panels.recentFilterValues} />
            </Card>

            <Card title="Recent artwork descriptions">
              <RecentDescriptions rows={panels.recentDescribeQueries} />
            </Card>

            <Card title="Most-viewed records">
              <TopColas rows={panels.topColas} />
            </Card>

            <Card title="Popular commodities">
              <BarList items={panels.commodityUsage} color="var(--green)" />
            </Card>

            <Card title="Popular origins">
              <BarList items={panels.originUsage} color="var(--green)" />
            </Card>

            <LatencyCard rows={panels.latency} overTime={panels.latencyOverTime} interval={data.interval} />

            <Card title="Request failures">
              <TimeSeries
                interval={data.interval}
                label="Total versus failed requests"
                points={panels.reliability}
                series={[
                  { key: 'total', label: 'Requests', color: 'var(--accent)' },
                  { key: 'failed', label: 'Failed', color: 'var(--red)' },
                ]}
              />
            </Card>

            <Card title="Error responses">
              <BarList items={panels.statusCodes} color="var(--red)" />
            </Card>

            <Card title="Image search">
              <TimeSeries
                interval={data.interval}
                label="Image searches performed, abandoned and lost"
                points={panels.imageSearchOverTime}
                series={[
                  { key: 'performed', label: 'Performed', color: 'var(--accent)' },
                  { key: 'abandoned', label: 'Abandoned', color: 'var(--gold-dark)' },
                  { key: 'stateLost', label: 'State lost', color: 'var(--red)' },
                ]}
              />
            </Card>

            <Card title="Uploaded image sizes">
              <BarList items={panels.uploadSizes} color="var(--gold-dark)" />
            </Card>

            <Card title="Map usage">
              <TimeSeries
                interval={data.interval}
                label="Map viewports, area summaries and label clicks over time"
                points={panels.mapOverTime}
                series={[
                  { key: 'viewports', label: 'Viewports', color: 'var(--accent)' },
                  { key: 'areas', label: 'Areas opened', color: 'var(--mint)' },
                  { key: 'markers', label: 'Labels clicked', color: 'var(--green)' },
                  { key: 'sessions', label: 'Sessions', color: 'var(--base-dark)' },
                ]}
              />
            </Card>

            <Card title="How the map is read">
              <BarList items={panels.mapModeUsage} color="var(--mint)" />
            </Card>

            <Card title="Map filters used">
              <BarList items={panels.mapFilterUsage} format={(k) => FILTER_LABELS[k] || k} />
            </Card>

            <Card title="Map zoom levels">
              <BarList
                items={panels.mapZoomUsage}
                color="var(--green)"
                format={(z) => `Zoom ${z}`}
              />
            </Card>
          </div>

          <p className="an-caption">
            Telemetry takes a few minutes to become queryable, so the most recent
            bucket may be incomplete.
            {data.interval === '1w'
              ? ' Weekly buckets start on Sunday (UTC), so the first and last weeks cover only part of a week.'
              : ''}
            {' '}Searches counts each search once, on its first page; later pages count
            only toward Result pages. Neither counts failed requests or the home
            page’s list of recent approvals. The recent lists show the latest 50
            entries, not every search, and leave out date filters.
            {showVisitors
              ? ' Visitors counts browsers by a pseudonymous id kept for up to 90 days, so the figure is an upper bound: a browser whose id is replaced during the range counts twice, as does one person on two devices, and browsers that opt out of tracking count once per session. Only events since visitor ids were introduced are counted.'
              : ''}
          </p>
        </>
      )}
    </div>
  );
}
