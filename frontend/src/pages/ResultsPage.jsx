import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import Icon from '../components/Icon.jsx';
import LabelThumb from '../components/LabelThumb.jsx';
import { StatusBadge, CatTag } from '../components/Badges.jsx';
import Highlight from '../components/Highlight.jsx';
import { queryTerms, quoteQuery } from '../lib/queryTerms.js';
import ScoreMeter, { toPct } from '../components/ScoreMeter.jsx';
import SlowNotice from '../components/SlowNotice.jsx';
import { api } from '../lib/api.js';
import { fmtDate } from '../lib/format.js';
import { readPendingImageSearch } from '../lib/imageSearchStore.js';
import { track } from '../lib/analytics.js';
import { groupDuplicates } from '../lib/duplicates.js';
import { downloadBlob, exportFilename, resultsToCsv } from '../lib/csv.js';
import { useAsync } from '../hooks/useAsync.js';
import { useDocumentTitle } from '../hooks/useDocumentTitle.js';
import { useIsMobile } from '../hooks/useIsMobile.js';

const PAGE_SIZE = 24;
// The wall fits several times more tiles on screen; 96 is under the API cap of
// 100 and divides evenly into most column counts.
const WALL_PAGE_SIZE = 96;

// Artwork wall tile width bounds (px).
const WALL_MIN = 56;
const WALL_MAX = 240;
const WALL_DEFAULT = 112;

// Image and describe results are unpaged, so anything past this is unreachable;
// ask for the API maximum rather than a text page's worth. Matching a label at
// rank ~40 out of the whole registry is a normal outcome for a loose artwork
// description, and at 24 those hits were simply cut off.
const VECTOR_LIMIT = 48;

// URL params that are search filters (as opposed to view/paging state).
const FILTER_KEYS = [
  'q',
  'ttbId',
  'brand',
  'fanciful',
  'applicant',
  'business',
  'permit',
  'permitName',
  'permitCity',
  'permitState',
  'submitter',
  'varietal',
  'qualification',
  'labelText',
  'commodity',
  'classType',
  'receivedBy',
  'applicationType',
  'source',
  'origin',
  'status',
  'dateFrom',
  'dateTo',
  'approvedWithin',
  'submittedFrom',
  'submittedTo',
  'appellation',
  'formula',
];

// Free-text fields whose terms can plausibly appear on the label artwork, in
// the order the detail page should prefer them when no broad `q` was given.
const HIGHLIGHT_KEYS = ['q', 'labelText', 'brand', 'fanciful', 'varietal', 'applicant', 'business'];

// Map a facet group name to the URL/API param it controls.
const FACET_PARAM = {
  commodity: 'commodity',
  source: 'source',
  origin: 'origin',
  status: 'status',
  permitState: 'permitState',
  classType: 'classType',
  brand: 'brand',
};

// Rolling approval windows offered in the sidebar, in years.
const APPROVED_WITHIN_YEARS = [1, 2, 3, 5, 10];

const yearsLabel = (n) => (Number(n) === 1 ? 'last year' : `last ${n} years`);

// Params that may repeat; they come out of the URL as arrays.
const MULTI_KEYS = ['classType'];

function paramsToObject(sp) {
  const o = {};
  for (const [k, v] of sp.entries()) o[k] = v;
  MULTI_KEYS.forEach((k) => {
    const all = sp.getAll(k).filter(Boolean);
    if (all.length) o[k] = all;
    else delete o[k];
  });
  return o;
}

const hasValue = (v) => (Array.isArray(v) ? v.length > 0 : Boolean(v));

// Keeps a long describe prompt from overrunning the browser tab title.
function clip(value, max = 60) {
  const s = String(value).trim();
  return s.length > max ? s.slice(0, max - 1) + '…' : s;
}

/* ---------- facet group ---------- */
function FacetGroup({ title, buckets, selected, onSelect }) {
  if (!buckets || !buckets.length) return null;
  return (
    <div className="facet">
      <div className="facet-title">{title}</div>
      {buckets.map((b) => (
        <label className="checkrow" key={b.value}>
          <input type="checkbox" checked={selected === b.value} onChange={() => onSelect(b.value)} />
          <span>{b.value}</span>
          <span className="count">{b.count}</span>
        </label>
      ))}
    </div>
  );
}

/* ---------- facet pick list ---------- */
// Origin and permit state can each return 50+ buckets, too many for checkboxes
// in a 250px rail.
const MULTI_PICKED = '__multi__';

// `multiCount` > 1 means several values arrived from the search form, which a
// single-value select can't show; picking any option replaces them.
function FacetSelect({ title, buckets, selected, multiCount = 0, allLabel, onChange }) {
  const list = buckets || [];
  if (!list.length && !selected && !multiCount) return null;
  const sorted = [...list].sort((a, b) => b.count - a.count || a.value.localeCompare(b.value));
  // A selected value can drop out of the buckets once other filters narrow the
  // set; keep it listed so the control never misreports itself as unfiltered.
  const options = selected && !list.some((b) => b.value === selected) ? [{ value: selected, count: 0 }, ...sorted] : sorted;
  const value = multiCount > 1 ? MULTI_PICKED : selected || '';
  return (
    <div className="facet">
      <div className="facet-title">{title}</div>
      <select className="select facet-select" aria-label={title} value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">{allLabel}</option>
        {multiCount > 1 && (
          <option value={MULTI_PICKED} disabled>
            {multiCount} selected
          </option>
        )}
        {options.map((b) => (
          <option key={b.value} value={b.value}>
            {b.count ? `${b.value} (${b.count.toLocaleString()})` : b.value}
          </option>
        ))}
      </select>
    </div>
  );
}

// Cross-modal scores are compressed into a narrow band, so describe mode ranks
// results rather than claiming a match percentage the numbers can't support.
function RankBadge({ n }) {
  return <span className="rank-badge mono">#{n}</span>;
}

// Sits beside the card rather than inside it: a button can't nest in a button.
function DupToggle({ e, onToggle, className = '' }) {
  if (!e.dupCount) return null;
  return (
    <button
      type="button"
      className={`dup-toggle ${className}`}
      aria-expanded={e.open}
      title={e.open ? 'Hide approvals with the same artwork' : 'Show approvals with the same artwork'}
      onClick={(ev) => {
        ev.stopPropagation();
        onToggle(e.r.id);
      }}
    >
      <Icon name="layers" size={12} />
      {e.open ? `Hide ${e.dupCount}` : `+${e.dupCount} near-identical`}
    </button>
  );
}

function DupMark({ e }) {
  return e.dupeOf ? <div className="dup-mark">Same artwork as #{e.rank}</div> : null;
}

/* ---------- views ---------- */
function GalleryView({ entries, criteria, isVector, showRank, onOpen, onToggle }) {
  const qTerms = isVector ? criteria.q : queryTerms(criteria.q);
  return (
    <div className="gallery-grid">
      {entries.map((e) => {
        const r = e.r;
        return (
          <div key={r.id} className={`g-cell${e.dupCount ? ' stacked' : ''}${e.dupeOf ? ' is-dupe' : ''}`}>
            <button className="g-card" onClick={() => onOpen(r.id, e.i)}>
              <div className="g-thumb">
                <LabelThumb rec={r} />
                {showRank ? (
                  <span className="g-score">{e.dupeOf ? '≈' : ''}#{e.rank}</span>
                ) : (
                  isVector && r.score != null && (
                    <span className="g-score">
                      <Icon name="sparkle" size={12} />
                      {toPct(r.score)}%
                    </span>
                  )
                )}
              </div>
              <div className="g-body">
                <div className="row between gap-8">
                  <CatTag rec={r} />
                  <StatusBadge status={r.status} />
                </div>
                <div className="g-brand">
                  <Highlight text={r.brand} q={criteria.brand || qTerms} />
                </div>
                <div className="g-fanciful">
                  <Highlight text={r.fanciful} q={criteria.fanciful || qTerms} />
                </div>
                <div className="g-meta mono">{r.ttbId}</div>
                <div className="g-meta">
                  {r.originFlag ? r.originFlag + ' ' : ''}{r.origin} · {fmtDate(r.approvalDate)}
                </div>
                <DupMark e={e} />
              </div>
            </button>
            <DupToggle e={e} onToggle={onToggle} className="overlay" />
          </div>
        );
      })}
    </div>
  );
}

// Fixed-position hover card beside a wall tile, flipped or dropped below when
// it would run off the viewport.
function WallPeek({ e, rect, isVector, showRank }) {
  const ref = useRef(null);
  const [pos, setPos] = useState(null);
  useLayoutEffect(() => {
    const w = ref.current.offsetWidth;
    const h = ref.current.offsetHeight;
    const m = 10;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    let left = rect.right + m;
    let top = Math.max(m, Math.min(rect.top, vh - h - m));
    if (left + w > vw - m) left = rect.left - w - m;
    if (left < m) {
      left = Math.max(m, Math.min(rect.left + rect.width / 2 - w / 2, vw - w - m));
      top = rect.bottom + m + h <= vh ? rect.bottom + m : Math.max(m, rect.top - h - m);
    }
    setPos({ left, top });
  }, [rect]);
  const r = e.r;
  return (
    <div ref={ref} className="wall-peek" role="tooltip" style={pos || { left: 0, top: 0, visibility: 'hidden' }}>
      <div className="wp-body">
        <div className="row between gap-8">
          <CatTag rec={r} />
          {showRank ? (
            <RankBadge n={e.rank} />
          ) : isVector && r.score != null ? (
            <span className="wp-score">
              <Icon name="sparkle" size={12} />
              {toPct(r.score)}%
            </span>
          ) : (
            <StatusBadge status={r.status} />
          )}
        </div>
        <div className="wp-brand">{r.brand}</div>
        {r.fanciful && <div className="wp-fanciful">{r.fanciful}</div>}
        {r.classType && <div className="wp-meta">{r.classType}</div>}
        {r.applicant && <div className="wp-meta">{r.applicant}</div>}
        <div className="wp-meta">
          {r.originFlag ? r.originFlag + ' ' : ''}{r.origin} · {fmtDate(r.approvalDate)}
        </div>
        <div className="wp-meta mono">{r.ttbId}</div>
        <DupMark e={e} />
      </div>
    </div>
  );
}

function WallView({ entries, isVector, showRank, onOpen, onToggle, tileSize }) {
  const [hover, setHover] = useState(null);
  // The card is fixed-position, so any scroll leaves it stranded.
  useEffect(() => {
    if (!hover) return undefined;
    const clear = () => setHover(null);
    window.addEventListener('scroll', clear, { passive: true, capture: true });
    window.addEventListener('resize', clear);
    return () => {
      window.removeEventListener('scroll', clear, { capture: true });
      window.removeEventListener('resize', clear);
    };
  }, [hover]);
  const show = (e, ev) => setHover({ e, rect: ev.currentTarget.getBoundingClientRect() });
  return (
    <>
      <div className="wall-grid" style={{ '--wall-size': `${tileSize}px` }} onMouseLeave={() => setHover(null)}>
        {entries.map((e) => {
          const r = e.r;
          return (
            <div key={r.id} className={`w-cell${e.dupeOf ? ' is-dupe' : ''}`}>
              <button
                className="w-tile"
                onClick={() => onOpen(r.id, e.i)}
                onMouseEnter={(ev) => show(e, ev)}
                onFocus={(ev) => show(e, ev)}
                onBlur={() => setHover(null)}
                aria-label={[r.brand, r.fanciful, r.ttbId].filter(Boolean).join(', ')}
              >
                <LabelThumb rec={r} />
              </button>
              {e.dupCount ? (
                <button
                  type="button"
                  className="w-dup"
                  aria-expanded={e.open}
                  title={e.open ? 'Hide approvals with the same artwork' : `Show ${e.dupCount} approvals with the same artwork`}
                  onClick={() => onToggle(r.id)}
                >
                  <Icon name="layers" size={11} />
                  {e.open ? '−' : `+${e.dupCount}`}
                </button>
              ) : null}
            </div>
          );
        })}
      </div>
      {hover && (
        <WallPeek
          key={hover.e.r.id}
          e={hover.e}
          rect={hover.rect}
          isVector={isVector}
          showRank={showRank}
        />
      )}
    </>
  );
}

function ListView({ entries, criteria, isVector, showRank, onOpen, onToggle }) {
  const qTerms = isVector ? criteria.q : queryTerms(criteria.q);
  return (
    <div className="list-view">
      {entries.map((e) => {
        const r = e.r;
        return (
          <div key={r.id} className={`l-cell${e.dupCount ? ' stacked' : ''}${e.dupeOf ? ' is-dupe' : ''}`}>
            <button className="l-row" onClick={() => onOpen(r.id, e.i)}>
              <div className="l-thumb">
                <LabelThumb rec={r} />
              </div>
              <div className="l-main">
                <div className="row gap-8" style={{ marginBottom: 4 }}>
                  <CatTag rec={r} />
                  <span className="muted mono" style={{ fontSize: 12 }}>
                    {r.classType}
                  </span>
                </div>
                <div className="l-brand">
                  <Highlight text={r.brand} q={criteria.brand || qTerms} /> <span className="l-fanciful">{r.fanciful}</span>
                </div>
                <div className="l-meta">
                  <span className="mono">{r.ttbId}</span>
                  <span>{r.originFlag ? r.originFlag + ' ' : ''}{r.origin}</span>
                  <span>
                    <Highlight text={r.applicant} q={criteria.applicant || criteria.permitName || qTerms} />
                  </span>
                  {r.permitId && <span className="mono">{r.permitId}</span>}
                  {r.permitState && (
                    <span>
                      {r.permitCity ? r.permitCity + ', ' : ''}
                      {r.permitState}
                    </span>
                  )}
                </div>
                <DupMark e={e} />
              </div>
              <div className="l-side">
                {showRank ? <RankBadge n={e.rank} /> : isVector && r.score != null ? <ScoreMeter score={r.score} /> : <StatusBadge status={r.status} />}
                <div className="muted" style={{ fontSize: 12.5, marginTop: 8 }}>
                  Approved {fmtDate(r.approvalDate)}
                </div>
                <span className="linkbtn" style={{ marginTop: 8 }}>
                  View COLA <Icon name="chevRight" size={14} />
                </span>
              </div>
            </button>
            <DupToggle e={e} onToggle={onToggle} className="bar" />
          </div>
        );
      })}
    </div>
  );
}

function TableView({ entries, criteria, isVector, showRank, onOpen, onToggle }) {
  const qTerms = isVector ? criteria.q : queryTerms(criteria.q);
  return (
    <div className="table-wrap panel">
      <table className="data-table">
        <thead>
          <tr>
            <th style={{ width: 52 }}></th>
            <th>Brand / Fanciful</th>
            <th>Class / Type</th>
            <th>Applicant / Permit</th>
            <th>Origin</th>
            <th>TTB ID</th>
            <th>Approved</th>
              <th>{showRank ? 'Rank' : isVector ? 'Match' : 'Status'}</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          {entries.map(({ r, ...e }) => (
            <tr key={r.id} className={e.dupeOf ? 'is-dupe' : undefined} onClick={() => onOpen(r.id, e.i)}>
              <td>
                <div className="t-thumb">
                  <LabelThumb rec={r} />
                </div>
              </td>
              <td>
                <div style={{ fontWeight: 700 }}>
                  <Highlight text={r.brand} q={criteria.brand || qTerms} />
                </div>
                <div className="muted" style={{ fontSize: 12.5 }}>
                  {r.fanciful}
                </div>
                <DupMark e={e} />
                <DupToggle e={{ r, ...e }} onToggle={onToggle} className="inline" />
              </td>
              <td>
                <CatTag rec={r} />
                <div className="muted" style={{ fontSize: 12, marginTop: 3 }}>
                  {r.classSub}
                </div>
              </td>
              <td>
                <div>
                  <Highlight text={r.applicant} q={criteria.applicant || criteria.permitName || qTerms} />
                </div>
                <div className="muted mono" style={{ fontSize: 12, marginTop: 3 }}>
                  {[r.permitId, r.permitState].filter(Boolean).join(' · ')}
                </div>
              </td>
              <td>{r.originFlag ? r.originFlag + ' ' : ''}{r.origin}</td>
              <td className="mono" style={{ fontSize: 12.5 }}>
                {r.ttbId}
              </td>
              <td style={{ whiteSpace: 'nowrap' }}>{fmtDate(r.approvalDate)}</td>
              <td>{showRank ? <RankBadge n={e.rank} /> : isVector && r.score != null ? <ScoreMeter score={r.score} compact /> : <StatusBadge status={r.status} />}</td>
              <td>
                <Icon name="chevRight" size={16} className="muted" />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/* ---------- approval window ---------- */
// A filter rather than a facet: it has no counts, so it shows while the facets
// load and when the aggregate was skipped.
function ApprovedWithin({ value, onChange }) {
  const options = value && !APPROVED_WITHIN_YEARS.includes(Number(value)) ? [Number(value), ...APPROVED_WITHIN_YEARS] : APPROVED_WITHIN_YEARS;
  return (
    <div className="facet">
      <div className="facet-title">Approved in</div>
      <select className="select facet-select" aria-label="Approved in" value={value || ''} onChange={(e) => onChange(e.target.value)}>
        <option value="">Any time</option>
        {options.map((n) => (
          <option key={n} value={String(n)}>
            The {yearsLabel(n)}
          </option>
        ))}
      </select>
    </div>
  );
}

/* ---------- export ---------- */
function ExportButton({ busy, disabled, onClick }) {
  return (
    <button
      type="button"
      className="btn secondary sm export-btn"
      disabled={disabled || busy}
      onClick={onClick}
      title="Save these results as a CSV file"
    >
      <Icon name="download" size={15} />
      {busy ? 'Exporting…' : 'Export CSV'}
    </button>
  );
}

/* ---------- active filter chips ---------- */
const CHIP_LABELS = {
  q: null,
  ttbId: 'TTB/Serial',
  brand: 'Brand',
  fanciful: 'Product',
  applicant: 'Applicant',
  business: 'Business or permit',
  permit: 'Permit',
  permitName: 'Permit holder',
  permitCity: 'Permit city',
  permitState: 'Permit state',
  submitter: 'Submitter',
  varietal: 'Varietal',
  qualification: 'Qualification',
  labelText: 'Label text',
  commodity: 'Commodity',
  classType: 'Class/Type',
  receivedBy: 'Received by',
  applicationType: 'Application type',
  source: 'Source',
  origin: 'Origin',
  status: 'Status',
  dateFrom: 'Approved from',
  dateTo: 'Approved to',
  approvedWithin: 'Approved',
  submittedFrom: 'Submitted from',
  submittedTo: 'Submitted to',
  appellation: 'Appellation',
  formula: 'Formula',
};

function ActiveChips({ criteria, onClearKey }) {
  const items = [];
  FILTER_KEYS.filter((k) => hasValue(criteria[k])).forEach((k) => {
    if (k === 'q') items.push({ k, key: k, label: quoteQuery(criteria[k]) });
    else if (k === 'approvedWithin') items.push({ k, key: k, label: `Approved in the ${yearsLabel(criteria[k])}` });
    else if (Array.isArray(criteria[k]))
      criteria[k].forEach((v) => items.push({ k, value: v, key: `${k}:${v}`, label: `${CHIP_LABELS[k]}: ${v}` }));
    else items.push({ k, key: k, label: `${CHIP_LABELS[k]}: ${criteria[k]}` });
  });
  if (!items.length) return null;
  return (
    <div className="chips" style={{ marginTop: 12 }}>
      {items.map((it) => (
        <span className="chip" key={it.key}>
          {it.label}
          <button onClick={() => onClearKey(it.k, it.value)} aria-label="Remove">
            <Icon name="close" size={12} />
          </button>
        </span>
      ))}
    </div>
  );
}

/* ---------- main ---------- */
export default function ResultsPage() {
  const navigate = useNavigate();
  const location = useLocation();
  const fromSearch = Boolean(location.state && location.state.fromSearch);
  const [searchParams, setSearchParams] = useSearchParams();
  const isMobile = useIsMobile();
  const criteria = paramsToObject(searchParams);
  const mode = criteria.mode || 'text';
  const isImg = mode === 'image';
  const isDescribe = mode === 'describe';
  // Both are ANN searches over label vectors: scored, unfaceted, unpaged.
  const isVector = isImg || isDescribe;
  const page = Math.max(1, parseInt(criteria.page || '1', 10) || 1);

  // Back to the form with the current query, so it reopens filled in.
  const modifySearch = () => {
    const sp = new URLSearchParams(searchParams);
    sp.delete('page');
    navigate({ pathname: '/', search: sp.toString() });
  };

  // Name the tab after whichever filter the user most likely typed: FILTER_KEYS
  // is ordered from the broadest query down to the narrower fields.
  const titleTerm = (() => {
    const key = FILTER_KEYS.find((k) => hasValue(criteria[k]));
    return key ? clip([].concat(criteria[key]).join(', ')) : '';
  })();
  useDocumentTitle(
    isImg
      ? 'Image search results'
      : isDescribe
        ? titleTerm
          ? `Artwork search: \u201C${titleTerm}\u201D`
          : 'Artwork search results'
        : titleTerm
          ? `Search: \u201C${titleTerm}\u201D`
          : 'Search results'
  );

  const [view, setViewState] = useState(() => localStorage.getItem('cola.view') || (window.matchMedia('(max-width: 720px)').matches ? 'list' : 'gallery'));

  // Default to compact list on mobile only when no explicit user preference is stored.
  useEffect(() => {
    if (isMobile && !localStorage.getItem('cola.view')) {
      setViewState('list');
    }
  }, [isMobile]);
  const pageSize = view === 'wall' ? WALL_PAGE_SIZE : PAGE_SIZE;
  const setView = (v) => {
    // Keep the first visible result in view when the page size changes.
    const nextSize = v === 'wall' ? WALL_PAGE_SIZE : PAGE_SIZE;
    if (!isVector && page > 1 && nextSize !== pageSize) {
      const nextPage = Math.floor(((page - 1) * pageSize) / nextSize) + 1;
      patchParams((p) => {
        if (nextPage <= 1) delete p.page;
        else p.page = String(nextPage);
      });
    }
    setViewState(v);
    localStorage.setItem('cola.view', v);
    track('view_mode_changed', { view: v, mode });
  };

  const [wallSize, setWallSizeState] = useState(() => {
    const n = parseInt(localStorage.getItem('cola.wallSize') || '', 10);
    return n >= WALL_MIN && n <= WALL_MAX ? n : WALL_DEFAULT;
  });
  const setWallSize = (n) => {
    setWallSizeState(n);
    localStorage.setItem('cola.wallSize', String(n));
  };

  const [groupDupes, setGroupDupesState] = useState(() => localStorage.getItem('cola.groupDupes') !== 'off');
  const setGroupDupes = (on) => {
    setGroupDupesState(on);
    localStorage.setItem('cola.groupDupes', on ? 'on' : 'off');
  };
  const [expanded, setExpanded] = useState(() => new Set());
  useEffect(() => setExpanded(new Set()), [searchParams.toString()]); // eslint-disable-line react-hooks/exhaustive-deps
  const toggleGroup = (id) =>
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  // Image-search payload was stashed by the search form (a File can't ride in a
  // URL); `isid` is the handle, so back-nav into these results finds it again.
  const pending = isImg ? readPendingImageSearch(criteria.isid) : null;

  // A refresh or a deep link has no live File, and the server never sees that
  // dead end because no request is made.
  const lossReported = useRef(null);
  useEffect(() => {
    if (!isImg || (pending && pending.file)) return;
    const handle = criteria.isid || '-';
    if (lossReported.current === handle) return;
    lossReported.current = handle;
    track('image_search_state_lost', {});
  });

  // Build the text-search query object passed to the API.
  const textParams = useMemo(() => {
    const p = { pageSize, page, facets: true };
    FILTER_KEYS.forEach((k) => {
      if (hasValue(criteria[k])) p[k] = criteria[k];
    });
    if (criteria.sort) p.sort = criteria.sort;
    return p;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams.toString(), pageSize]);

  const textState = useAsync((signal) => api.searchColas(textParams, signal), [searchParams.toString(), pageSize], {
    skip: isVector,
    cacheKey: `text:${pageSize}:${searchParams.toString()}`,
  });

  const imageState = useAsync(
    (signal) => api.searchByImage({ file: pending.file, commodity: criteria.commodity, limit: VECTOR_LIMIT }, signal),
    [searchParams.toString()],
    { skip: !isImg || !pending || !pending.file, cacheKey: `image:${searchParams.toString()}` }
  );

  const describeState = useAsync(
    (signal) => api.searchByDescription({ q: criteria.q, commodity: criteria.commodity, limit: VECTOR_LIMIT }, signal),
    [searchParams.toString()],
    { skip: !isDescribe, cacheKey: `describe:${searchParams.toString()}` }
  );

  const state = isImg ? imageState : isDescribe ? describeState : textState;
  const data = state.data;
  const loading = isImg ? (pending && pending.file ? state.loading : false) : state.loading;
  const rows = (data && data.items) || [];
  const groups = useMemo(() => (isVector ? groupDuplicates(rows) : []), [rows, isVector]);
  const hasDupes = groups.length < rows.length;
  const grouping = isVector && groupDupes && hasDupes;
  // `i` is the position in the API list (what result_clicked reports); `rank`
  // numbers distinct artwork, so a folded group never skips a rank.
  const entries = useMemo(() => {
    if (!grouping) return rows.map((r, i) => ({ r, i, rank: i + 1 }));
    const pos = new Map(rows.map((r, i) => [r.id, i]));
    const out = [];
    groups.forEach((g, k) => {
      const open = expanded.has(g.lead.id);
      out.push({ r: g.lead, i: pos.get(g.lead.id), rank: k + 1, dupCount: g.dupes.length, open });
      if (open) g.dupes.forEach((d) => out.push({ r: d, i: pos.get(d.id), rank: k + 1, dupeOf: g.lead.id }));
    });
    return out;
  }, [rows, groups, grouping, expanded]);
  // `q` is the artwork description in describe mode, so highlighting it against
  // brand and applicant text would just be noise.
  const highlightCriteria = isDescribe ? { ...criteria, q: '' } : criteria;
  const total = data ? data.total : 0;
  const totalCapped = Boolean(data && data.totalIsCapped);
  const facets = (data && data.facets) || null;
  // The API refuses pages past 500; don't offer links the server will reject.
  const pageCount = Math.min(500, Math.max(1, Math.ceil((total || 0) / pageSize)));

  function patchParams(mutator) {
    const next = paramsToObject(searchParams);
    mutator(next);
    setSearchParams(next);
  }

  function selectFacet(group, value) {
    patchParams((p) => {
      const key = FACET_PARAM[group];
      if (p[key] === value) delete p[key];
      else p[key] = value;
      delete p.page;
    });
  }

  // Pick lists set outright rather than toggling: '' is the "all" option.
  function setFacet(group, value) {
    patchParams((p) => {
      const key = FACET_PARAM[group];
      if (value) p[key] = value;
      else delete p[key];
      delete p.page;
    });
  }

  // Removes one value of a repeatable filter, or the whole filter otherwise.
  function clearKey(k, value) {
    patchParams((p) => {
      if (value !== undefined && Array.isArray(p[k])) {
        const rest = p[k].filter((v) => v !== value);
        if (rest.length) p[k] = rest;
        else delete p[k];
      } else {
        delete p[k];
      }
      delete p.page;
    });
  }

  function setSort(sort) {
    patchParams((p) => {
      if (sort === 'relevance') delete p.sort;
      else p.sort = sort;
      delete p.page;
    });
  }

  function goPage(n) {
    patchParams((p) => {
      if (n <= 1) delete p.page;
      else p.page = String(n);
    });
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  const activeFacet = (group) => criteria[FACET_PARAM[group]] || null;
  const classTypes = criteria.classType || [];
  const hasActiveFacets = Object.values(FACET_PARAM).some((k) => criteria[k]) || Boolean(criteria.approvedWithin);
  const View = { gallery: GalleryView, wall: WallView, list: ListView }[view] || TableView;
  // Carry the search term so the detail page can highlight matching label text.
  // In describe mode `q` is an artwork prompt, not text to look for.
  const detailHref = (id) => {
    const keys = isDescribe ? HIGHLIGHT_KEYS.filter((k) => k !== 'q') : HIGHLIGHT_KEYS;
    const key = keys.find((k) => (criteria[k] || '').trim());
    const term = key ? criteria[key].trim() : '';
    return `/cola/${encodeURIComponent(id)}${term ? `?q=${encodeURIComponent(term)}` : ''}`;
  };
  const onOpen = (id, rank) => {
    track('result_clicked', {
      rank: typeof rank === 'number' ? (page - 1) * pageSize + rank + 1 : -1,
      view,
      mode,
    });
    navigate(detailHref(id));
  };

  // Text results are exported by the server, which reaches every match up to
  // its cap; vector results exist only as the rows already loaded.
  const [exporting, setExporting] = useState(false);
  const [exportNote, setExportNote] = useState(null);
  useEffect(() => setExportNote(null), [searchParams.toString()]); // eslint-disable-line react-hooks/exhaustive-deps
  const exportResults = async () => {
    setExportNote(null);
    if (isVector) {
      // The rank on screen numbers distinct artwork, so with grouping on a
      // folded duplicate shares its lead's rank; the file says the same.
      // Collapsed duplicates are not in `entries`, so take theirs from the groups.
      const rankOf = new Map(entries.map((e) => [e.r.id, e.rank]));
      if (grouping) groups.forEach((g, k) => g.dupes.forEach((d) => rankOf.set(d.id, k + 1)));
      const extra = isDescribe
        ? [['Rank', (r, i) => rankOf.get(r.id) ?? i + 1]]
        : [['Match %', (r) => (r.score != null ? toPct(r.score) : '')]];
      const csv = resultsToCsv(rows, extra);
      downloadBlob(new Blob([csv], { type: 'text/csv;charset=utf-8' }), exportFilename(isDescribe ? 'cola-artwork-search' : 'cola-image-search'));
      track('vector_results_exported', { mode, rows: rows.length });
      return;
    }
    const { page: _p, pageSize: _s, facets: _f, ...params } = textParams;
    setExporting(true);
    try {
      const { blob, rows: n, truncated } = await api.exportColas(params);
      downloadBlob(blob, exportFilename());
      if (truncated) {
        setExportNote({ text: `Saved the first ${n.toLocaleString()} results. Narrow the filters to export the rest.` });
      }
    } catch (err) {
      setExportNote({
        error: true,
        text: err && err.status === 504 ? 'The export took too long. Narrow the filters and try again.' : (err && err.message) || 'The export failed.',
      });
    } finally {
      setExporting(false);
    }
  };

  // A search submitted from the home page that matches exactly one label (e.g. a
  // COLA ID) skips the one-row list. Replacing this entry means Back returns to
  // the form; refining facets here, or arriving via a link, never auto-opens.
  const singleMatch =
    !isVector && fromSearch && page === 1 && !loading && !state.error && !totalCapped && total === 1 && rows.length === 1
      ? rows[0].id
      : null;
  // Layout effect so the one-row list never paints before the redirect.
  useLayoutEffect(() => {
    if (singleMatch == null) return;
    track('single_result_opened', { mode });
    navigate(detailHref(singleMatch), { replace: true, state: { singleResult: true } });
  }, [singleMatch]); // eslint-disable-line react-hooks/exhaustive-deps

  // Image mode with no stashed file (e.g. deep link / refresh): prompt to restart.
  if (isImg && (!pending || !pending.file)) {
    return (
      <div className="results-page">
        <div className="results-bar">
          <div className="wrap">
            <button className="linkbtn" onClick={() => navigate('/')}>
              <Icon name="chevLeft" size={16} /> New search
            </button>
          </div>
        </div>
        <div className="wrap" style={{ padding: '48px 0' }}>
          <div className="empty panel">
            <Icon name="image" size={34} className="muted" />
            <h3 style={{ marginTop: 12 }}>Upload an image to search</h3>
            <p className="muted">Image results can't be reopened from a link. Start a new image search to find similar labels.</p>
            <button className="btn secondary sm" onClick={() => navigate({ pathname: '/', search: '?mode=image' })}>
              Go to image search
            </button>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="results-page">
      <div className="results-bar">
        <div className="wrap">
          <button className="linkbtn" onClick={modifySearch}>
            <Icon name="chevLeft" size={16} /> Modify search
          </button>
          {isImg ? (
            <div className="img-query">
              <div className="iq-thumb">
                {pending.url ? <img src={pending.url} alt="Query" style={{ width: '100%', height: '100%', objectFit: 'cover' }} /> : <Icon name="image" size={22} />}
              </div>
              <div>
                <div style={{ fontWeight: 700 }}>Visual similarity results</div>
                <div className="muted" style={{ fontSize: 13 }}>
                  {pending.name || 'uploaded-label.jpg'} · ranked by match score
                </div>
              </div>
            </div>
          ) : isDescribe ? (
            <div className="img-query">
              <div className="iq-thumb">
                <Icon name="sparkle" size={22} />
              </div>
              <div>
                <div style={{ fontWeight: 700 }}>Labels matching your description</div>
                <div className="muted" style={{ fontSize: 13 }}>
                  “{criteria.q}” · closest artwork first
                </div>
              </div>
            </div>
          ) : (
            <ActiveChips criteria={criteria} onClearKey={clearKey} />
          )}
        </div>
      </div>

      <div className={`wrap results-layout${isVector ? ' no-facets' : ''}`}>
        {!isVector && (
          <aside className="facets panel" data-tour="results-facets">
            <div className="row between" style={{ marginBottom: 6 }}>
              <div className="section-title">Refine results</div>
              {hasActiveFacets && (
                <button
                  className="linkbtn"
                  onClick={() =>
                    patchParams((p) => {
                      Object.values(FACET_PARAM).forEach((k) => delete p[k]);
                      delete p.approvedWithin;
                      delete p.page;
                    })
                  }
                >
                  Reset
                </button>
              )}
            </div>
            <ApprovedWithin
              value={criteria.approvedWithin}
              onChange={(v) =>
                patchParams((p) => {
                  if (v) p.approvedWithin = v;
                  else delete p.approvedWithin;
                  delete p.page;
                })
              }
            />
            {facets ? (
              <>
                <FacetGroup title="Commodity" buckets={facets.commodity} selected={activeFacet('commodity')} onSelect={(v) => selectFacet('commodity', v)} />
                <FacetGroup title="Status" buckets={facets.status} selected={activeFacet('status')} onSelect={(v) => selectFacet('status', v)} />
                <FacetGroup title="Source" buckets={facets.source} selected={activeFacet('source')} onSelect={(v) => selectFacet('source', v)} />
                <FacetSelect
                  title="Origin"
                  buckets={facets.origin}
                  selected={activeFacet('origin')}
                  allLabel="All origins"
                  onChange={(v) => setFacet('origin', v)}
                />
                <FacetSelect
                  title="Permit state"
                  buckets={facets.permitState}
                  selected={activeFacet('permitState')}
                  allLabel="All permit states"
                  onChange={(v) => setFacet('permitState', v)}
                />
                <FacetSelect
                  title="Class / Type"
                  buckets={facets.classType}
                  selected={classTypes.length === 1 ? classTypes[0] : null}
                  multiCount={classTypes.length}
                  allLabel="All class/types"
                  onChange={(v) => setFacet('classType', v)}
                />
                <FacetSelect
                  title="Brand"
                  buckets={facets.brand}
                  selected={activeFacet('brand')}
                  allLabel="All brands"
                  onChange={(v) => setFacet('brand', v)}
                />
              </>
            ) : data ? (
              <div className="muted" style={{ fontSize: 13 }}>
                Filter counts aren&apos;t available for this combination of filters.
              </div>
            ) : (
              <div className="muted" style={{ fontSize: 13 }}>Loading filters…</div>
            )}
          </aside>
        )}

        <div className="results-main">
          <div className="results-toolbar">
            <div>
              <div style={{ fontSize: 22, fontWeight: 800 }}>
                {loading ? 'Searching…' : grouping ? (
                  <>
                    {groups.length.toLocaleString()} distinct {groups.length === 1 ? 'label' : 'labels'}
                  </>
                ) : (
                  <>
                    {total.toLocaleString()}{totalCapped ? '+' : ''}{' '}
                    {total === 1 ? 'result' : 'results'}
                  </>
                )}
              </div>
              {!loading && (
                <div className="muted" style={{ fontSize: 13.5 }}>
                  {grouping
                    ? `${rows.length.toLocaleString()} approvals · near-identical artwork grouped`
                    : isVector
                      ? 'Similar labels in the registry'
                      : 'Matching certificates of label approval'}
                </div>
              )}
            </div>
            <div className="row gap-16 wrap-flex" data-tour="results-views">
              {isVector && hasDupes && !loading && (
                <label className="checkrow dup-switch" title="Fold approvals whose label image is near-identical to a higher-ranked result">
                  <input type="checkbox" checked={groupDupes} onChange={(e) => setGroupDupes(e.target.checked)} />
                  <span>Group near-identical</span>
                </label>
              )}
              {!isVector && (
                <div className="row gap-8">
                  <span className="muted" style={{ fontSize: 13, fontWeight: 600 }}>
                    Sort
                  </span>
                  <select
                    className="select"
                    style={{ height: 38, width: 'auto', fontSize: 14 }}
                    value={criteria.sort || 'relevance'}
                    onChange={(e) => setSort(e.target.value)}
                  >
                    <option value="relevance">Relevance</option>
                    <option value="approvalDate">Newest approval</option>
                    <option value="brand">Brand (A–Z)</option>
                    <option value="applicant">Applicant (A–Z)</option>
                  </select>
                </div>
              )}
              {view === 'wall' && (
                <label className="wall-size" title="Artwork size">
                  <Icon name="image" size={13} />
                  <input
                    type="range"
                    min={WALL_MIN}
                    max={WALL_MAX}
                    step={8}
                    value={wallSize}
                    onChange={(e) => setWallSize(Number(e.target.value))}
                    aria-label="Artwork size"
                  />
                  <Icon name="image" size={19} />
                </label>
              )}
              <ExportButton busy={exporting} disabled={loading || Boolean(state.error) || rows.length === 0} onClick={exportResults} />
              <div className="seg">
                <button className={view === 'gallery' ? 'active' : ''} onClick={() => setView('gallery')} title="Gallery">
                  <Icon name="grid" />
                </button>
                <button className={view === 'wall' ? 'active' : ''} onClick={() => setView('wall')} title="Artwork wall">
                  <Icon name="wall" />
                </button>
                <button className={view === 'list' ? 'active' : ''} onClick={() => setView('list')} title="List">
                  <Icon name="list" />
                </button>
                <button className={view === 'table' ? 'active' : ''} onClick={() => setView('table')} title="Table">
                  <Icon name="table" />
                </button>
              </div>
            </div>
          </div>

          {exportNote && (
            <div className={`export-note${exportNote.error ? ' error' : ''}`} role="status">
              <Icon name="info" size={15} />
              <span>{exportNote.text}</span>
              <button type="button" className="linkbtn" onClick={() => setExportNote(null)} aria-label="Dismiss">
                <Icon name="close" size={12} />
              </button>
            </div>
          )}

          <SlowNotice
            active={loading && !state.error}
            title={isVector ? 'Comparing label artwork' : 'This is a complex search'}
            detail={
              isVector
                ? 'Your query is being matched against millions of label images, which can take several seconds.'
                : 'Search terms combined with filters are checked across millions of approvals and label text, which can take several seconds.'
            }
            stillDetail={
              isVector
                ? 'Still working. The first visual search in a while can take up to half a minute; later ones are faster.'
                : 'Still working. The most complex searches can take up to 15 seconds.'
            }
          />

          {state.error ? (
            <div className="empty panel">
              <Icon name="info" size={34} className="muted" />
              <h3 style={{ marginTop: 12 }}>
                {state.error.status === 429 ? 'Too many searches right now' : 'Something went wrong'}
              </h3>
              <p className="muted">{state.error.message || 'The search could not be completed.'}</p>
              <button className="btn secondary sm" onClick={modifySearch}>
                Back to search
              </button>
            </div>
          ) : loading && view === 'wall' ? (
            <div className="wall-grid" style={{ '--wall-size': `${wallSize}px` }}>
              {Array.from({ length: 24 }).map((_, i) => (
                <div key={i} className="skel" style={{ aspectRatio: '4/5' }}></div>
              ))}
            </div>
          ) : loading ? (
            <div className="gallery-grid">
              {Array.from({ length: 6 }).map((_, i) => (
                <div key={i} className="g-card">
                  <div className="skel" style={{ aspectRatio: '4/5' }}></div>
                  <div className="g-body">
                    <div className="skel" style={{ height: 14, width: '60%', marginBottom: 8 }}></div>
                    <div className="skel" style={{ height: 12, width: '90%' }}></div>
                  </div>
                </div>
              ))}
            </div>
          ) : rows.length === 0 ? (
            <div className="empty panel">
              <Icon name="search" size={34} className="muted" />
              <h3 style={{ marginTop: 12 }}>No matching labels</h3>
              <p className="muted">
                {isDescribe
                  ? 'Try describing colors, shapes, and motifs rather than naming a brand.'
                  : 'Try removing a filter or broadening your search terms.'}
              </p>
              <button className="btn secondary sm" onClick={modifySearch}>
                Modify search
              </button>
            </div>
          ) : (
            <>
              <View
                entries={entries}
                criteria={highlightCriteria}
                isVector={isVector}
                showRank={isDescribe}
                onOpen={onOpen}
                onToggle={toggleGroup}
                tileSize={wallSize}
              />
              {!isVector && pageCount > 1 && (
                <div className="row between" style={{ marginTop: 24, alignItems: 'center' }}>
                  <button className="btn secondary sm" disabled={page <= 1} onClick={() => goPage(page - 1)}>
                    <Icon name="chevLeft" size={16} /> Previous
                  </button>
                  <span className="muted" style={{ fontSize: 13.5 }}>
                    Page {page} of {pageCount}
                  </span>
                  <button className="btn secondary sm" disabled={page >= pageCount} onClick={() => goPage(page + 1)}>
                    Next <Icon name="chevRight" size={16} />
                  </button>
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
