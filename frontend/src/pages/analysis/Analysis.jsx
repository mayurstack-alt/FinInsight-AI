import { lazy, Suspense, useRef } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import {
  ChevronLeft,
  Download,
  LayoutGrid,
  Table2,
  ChartNoAxesCombined,
  ChartPie,
  ShieldCheck,
} from 'lucide-react'
import { useReports, useAction, active, outcome } from '../../lib/reports'
import { Feedback, Badge } from '../../components/ReportUI'
import { fy, label } from './format'
import Overview from './Overview'
import Risks from './Risks'
import { AttemptContext, sameAttempt } from './sources'
import { Statements, Ratios } from './Tables'
import './analysis.css'
import './evidence.css'
const Trends = lazy(() => import('./Trends'))
const tabs = [
  ['indicators', 'Overview', LayoutGrid, Overview],
  ['statements', 'Financial Statements', Table2, Statements],
  ['ratios', 'Financial Ratios', ChartPie, Ratios],
  ['trends', 'Historical Trends', ChartNoAxesCombined, Trends],
  ['risks', 'Risk Assessment', ShieldCheck, Risks],
]
export default function Analysis({ rid }) {
  const root = '/dashboard/reports/' + encodeURIComponent(rid)
  const summary = useReports(root + '/summary', undefined, (d) =>
    active(d?.overview.report_status),
  )
  const action = useAction()
  const data = summary.data
  const o = data?.overview
  return (
    <div className="analysis">
      <Link to="/reports" className="back">
        <ChevronLeft />
        My reports
      </Link>
      <Feedback query={summary} />
      {data && !summary.error && (
        <>
          <div className="company-head">
            <div>
              <h1>
                {o.company_name || 'Annual report'}{' '}
                <span>
                  {fy(o.financial_year || o.declared_reporting_period)}
                </span>
              </h1>
              <ul>
                {[
                  o.industry,
                  o.scope && label(o.scope),
                  o.reporting_currency,
                  o.source_monetary_scale &&
                    'Source scale · ' + o.source_monetary_scale,
                ]
                  .filter(Boolean)
                  .map((x) => (
                    <li key={x}>{x}</li>
                  ))}
              </ul>
            </div>
            <button
              className="secondary"
              disabled={action.isPending}
              onClick={() => action.mutate({ action: 'download', rid })}
            >
              <Download />
              Download PDF
            </button>
          </div>
          <div className="statuses">
            <Badge status={o.report_status} />
            {outcome(o.analysis_outcome)}
            {o.report_status !== o.technical_status &&
              data.processing_attempt_id &&
              ' · Last successful attempt · ' + label(o.technical_status)}
          </div>
          {data.limitations
            .filter(
              (x) =>
                x.includes('uploaded report period') ||
                x.includes('too little verified financial data') ||
                x.includes('outside the supported') ||
                x.includes('predates the dashboard'),
            )
            .map((x) => (
              <p className="caution" key={x}>
                {x}
              </p>
            ))}
          {data.processing_attempt_id ? (
            <Panels
              key={data.processing_attempt_id}
              root={root}
              summary={data}
            />
          ) : (
            <div className="paper no-data">
              <h2>No financial results yet</h2>
              <p>{data.limitations[0]}</p>
              <Link className="underline mt-4" to={'/reports/' + rid}>
                View processing status
              </Link>
            </div>
          )}
        </>
      )}
    </div>
  )
}
function Panels({ root, summary }) {
  const [params, change] = useSearchParams()
  const index = Math.max(
    0,
    tabs.findIndex(([key]) => key === params.get('tab')),
  )
  const [section, , , Panel] = tabs[index]
  const attempt = summary.processing_attempt_id
  const q = useReports(root + '/' + section, { attempt_id: attempt })
  const refs = useRef([])
  function select(i) {
    change(i ? { tab: tabs[i][0] } : {}, { replace: true })
    refs.current[i].focus()
  }
  function keys(e) {
    const next = {
      ArrowLeft: (index + tabs.length - 1) % tabs.length,
      ArrowRight: (index + 1) % tabs.length,
      Home: 0,
      End: tabs.length - 1,
    }[e.key]
    if (next != null) {
      e.preventDefault()
      select(next)
    }
  }
  const matching = sameAttempt(summary, q.data)
  return (
    <>
      <div role="tablist" aria-label="Financial analysis" onKeyDown={keys}>
        {tabs.map(([key, name, Icon], i) => (
          <button
            key={key}
            role="tab"
            id={key}
            ref={(node) => {
              refs.current[i] = node
            }}
            aria-selected={index === i}
            aria-controls="financial-panel"
            tabIndex={index === i ? 0 : -1}
            onClick={() => select(i)}
          >
            <Icon />
            {name}
          </button>
        ))}
      </div>
      <section
        role="tabpanel"
        id="financial-panel"
        key={section}
        aria-labelledby={section}
        tabIndex={0}
      >
        <Suspense
          fallback={
            <div className="skeleton" role="status">
              Loading charts…
            </div>
          }
        >
          {q.data && !matching ? (
            <div className="problem" role="alert">
              These results belong to a different report or attempt. Refresh the
              page.
            </div>
          ) : (
            <>
              {section !== 'indicators' && <Feedback query={q} />}
              {(section === 'indicators' || (matching && !q.error)) && (
                <AttemptContext.Provider value={summary}>
                  <Panel summary={summary} data={q.data?.[section]} query={q} />
                </AttemptContext.Provider>
              )}
            </>
          )}
        </Suspense>
      </section>
    </>
  )
}
