import { lazy, Suspense, useContext, useEffect, useState, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Link, useLocation, useParams, useSearchParams } from 'react-router-dom'
import {
  Files,
  CheckCircle2,
  Clock3,
  AlertCircle,
  Search,
  ArrowRight,
  FileText,
  ChevronRight,
  ChevronLeft,
  RotateCw,
  Download,
  LoaderCircle,
} from 'lucide-react'
import {
  ReportsContext,
  useReports,
  states,
  date,
  active,
  outcome,
  useAction,
} from '../lib/reports'
import { Actions, Feedback, UploadLink, Badge } from '../components/ReportUI'
import UploadReport from './UploadReport'
const recent = '/dashboard/recent-reports'
const Analysis = lazy(() => import('./analysis/Analysis'))
export default function Reports({ user }) {
  const { pathname } = useLocation()
  const { reportId } = useParams()
  const [toast, set] = useState()
  useEffect(() => {
    if (toast) {
      const timer = setTimeout(() => set(null), 4600)
      return () => clearTimeout(timer)
    }
  }, [toast])
  return (
    <ReportsContext.Provider
      value={{ id: user.id, notify: (text, error) => set({ text, error }) }}
    >
      {toast && (
        <div role={toast.error ? 'alert' : 'status'} className="notice">
          {toast.error ? <AlertCircle /> : <CheckCircle2 />}
          {toast.text}
        </div>
      )}
      {reportId && pathname.replace(/\/$/, '').endsWith('/analysis') ? (
        <Suspense
          fallback={
            <div className="skeleton" role="status">
              <span className="sr-only">Loading analysis</span>
            </div>
          }
        >
          <Analysis key={reportId} rid={reportId} />
        </Suspense>
      ) : reportId ? (
        <Details key={reportId} rid={reportId} />
      ) : pathname === '/reports/upload' ? (
        <UploadReport />
      ) : pathname === '/dashboard' ? (
        <Dashboard user={user} />
      ) : (
        <Library />
      )}
    </ReportsContext.Provider>
  )
}
function Dashboard({ user }) {
  const summary = useReports(
    '/reports/overview',
    undefined,
    (d) => d && d.counts.pending + d.counts.processing > 0,
  )
  const c = summary.data?.counts
  const name = user.full_name?.split(' ')[0] || user.email?.split('@')[0]
  return (
    <>
      <div className="page-title">
        <div>
          <h1>Welcome back{name ? ', ' + name : ''}</h1>
          <p>Here’s what’s happening with your annual reports.</p>
        </div>
        <UploadLink />
      </div>
      <Feedback query={summary} />
      {c && !summary.error && (
        <div className="numbers">
          {[
            [
              Files,
              'Total reports',
              Object.values(c).reduce((a, b) => a + b, 0),
            ],
            [CheckCircle2, 'Completed', c.completed],
            [Clock3, 'Processing', c.processing + c.pending],
            [AlertCircle, 'Failed', c.failed],
          ].map(([Icon, label, n]) => (
            <article className="paper" key={label}>
              <div>
                <Icon />
                {label}
              </div>
              <strong>{n}</strong>
              {label === 'Processing' && c.pending > 0 && (
                <small>{c.pending} queued</small>
              )}
            </article>
          ))}
        </div>
      )}
      <div className="paper report-list">
        <div className="table-title">
          <h2>Recent reports</h2>
          <Link to="/reports">
            View all <ArrowRight />
          </Link>
        </div>
        <List params={{ limit: 5 }} />
      </div>
    </>
  )
}
function Library() {
  const [params, change] = useSearchParams()
  const search = params.get('search') || ''
  const status = params.get('status') || ''
  const page = Math.max(1, parseInt(params.get('page'), 10) || 1)
  const [draft, set] = useState(search)
  useEffect(() => {
    set(search)
  }, [search])
  useEffect(() => {
    if (draft.trim() === search) return
    const timer = setTimeout(
      () => change({ search: draft.trim(), status }, { replace: true }),
      350,
    )
    return () => clearTimeout(timer)
  }, [draft, search, status, change])
  return (
    <>
      <div className="page-title">
        <div>
          <h1>My reports</h1>
          <p>Manage your annual reports, newest first.</p>
        </div>
        <UploadLink />
      </div>
      <div className="paper report-list">
        <div className="filters">
          <label>
            <Search />
            <input
              type="search"
              aria-label="Search reports"
              maxLength={255}
              placeholder="Company or year"
              value={draft}
              onChange={(e) => set(e.target.value)}
            />
          </label>
          <select
            aria-label="Processing status"
            value={status}
            onChange={(e) => change({ search, status: e.target.value })}
          >
            <option value="">All statuses</option>
            {Object.entries(states).map(([key, label]) => (
              <option key={key} value={key}>
                {label}
              </option>
            ))}
          </select>
        </div>
        <List
          params={{
            search: search || undefined,
            status: status || undefined,
            limit: 5,
            offset: (page - 1) * 5,
          }}
          page={page}
          go={(p) => change({ search, status, page: p })}
        />
      </div>
    </>
  )
}
function List({ params, page, go }) {
  const q = useReports(recent, params, (data) =>
    data?.items.some((r) => active(r.processing_status)),
  )
  const data = q.data
  if (!data || q.error) return <Feedback query={q} />
  const pages = Math.max(1, Math.ceil(data.total / params.limit))
  return (
    <>
      {!data.items.length ? (
        <div className="no-data">
          <Files />
          <h2>
            {params.search || params.status
              ? 'No matching reports'
              : page > 1
                ? 'No more reports'
                : 'No reports yet'}
          </h2>
          <p>
            {params.search || params.status
              ? 'Try another company, year or status.'
              : page > 1
                ? 'Return to the previous page.'
                : 'Upload an annual report to get started.'}
          </p>
        </div>
      ) : (
        <table>
          <thead>
            <tr>
              {[
                'Company',
                'Financial year',
                'Uploaded',
                'Status',
                'Health score',
                'Actions',
              ].map((t) => (
                <th key={t}>{t}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data.items.map((row) => (
              <tr key={row.report_id}>
                <td>
                  <Link to={'/reports/' + row.report_id}>
                    <FileText />
                    {row.company_name}
                  </Link>
                </td>
                <td data-label="Financial year">{row.reporting_period}</td>
                <td data-label="Uploaded">{date(row.uploaded_at)}</td>
                <td data-label="Status">
                  <div>
                    <Badge status={row.processing_status} />
                    {row.processing_status === 'completed' &&
                      row.financial_analysis_availability !== 'available' && (
                        <small>
                          {outcome(row.financial_analysis_availability)}
                        </small>
                      )}
                  </div>
                </td>
                <td data-label="Health score">
                  {row.health_score == null ? (
                    <span className="muted">Unavailable</span>
                  ) : (
                    <strong>
                      {row.health_score}{' '}
                      <span className="grade" data-grade={row.grade}>
                        {row.grade}
                      </span>
                    </strong>
                  )}
                </td>
                <td>
                  <Actions row={row} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {page && (pages > 1 || page > 1) ? (
        <div className="pager">
          <span>{data.total} reports</span>
          <button
            disabled={page === 1}
            aria-label="Previous page"
            onClick={() => go(Math.min(page - 1, pages))}
          >
            <ChevronLeft />
          </button>
          {page} / {pages}
          <button
            disabled={!data.has_more}
            aria-label="Next page"
            onClick={() => go(page + 1)}
          >
            <ChevronRight />
          </button>
        </div>
      ) : null}
    </>
  )
}
function Details({ rid }) {
  const { id } = useContext(ReportsContext)
  const client = useQueryClient()
  const action = useAction()
  const path = '/reports/' + encodeURIComponent(rid)
  const info = useReports(path)
  const q = useReports(
    path + '/status',
    undefined,
    (d) => active(d?.status),
    !!info.data && !info.error,
  )
  const s = q.error ? undefined : q.data?.status
  const prev = useRef()
  useEffect(() => {
    if (s && !active(s) && active(prev.current ?? info.data?.status)) {
      client.invalidateQueries({ queryKey: ['reports', id, recent] })
      client.invalidateQueries({
        queryKey: ['reports', id, '/reports/overview'],
      })
    }
    if (s) prev.current = s
  }, [client, id, s, info.data?.status])
  const r = info.data
  return (
    <>
      <Link className="back" to="/reports">
        <ChevronLeft />
        My reports
      </Link>
      <Feedback query={info} />
      {r && !info.error && (
        <section className="paper detail">
          <h1>
            {r.company_name} · {r.reporting_period}
          </h1>
          <p>
            {r.original_filename} · Uploaded {date(r.created_at)}
          </p>
          <Feedback query={q} />
          {s && (
            <div role="status">
              <Badge status={s} />
              {active(s) && (
                <p>
                  <LoaderCircle className="animate-spin" />
                  {q.data.awaiting_publication
                    ? 'Waiting for the processing queue.'
                    : 'You can leave this page and check back later.'}
                </p>
              )}
              {s === 'failed' && (
                <p>
                  Processing failed. Retry the report or upload a readable,
                  unlocked annual report PDF.
                </p>
              )}
              {s === 'completed' && (
                <>
                  <h2>{outcome(q.data.analysis_outcome)}</h2>
                  <p>
                    {q.data.analysis_limitations?.[0] || 'Processing finished.'}
                  </p>
                </>
              )}
            </div>
          )}
          <div className="buttons">
            {s === 'completed' && (
              <Link className="primary" to={path + '/analysis'}>
                View analysis <ArrowRight />
              </Link>
            )}
            {(s === 'failed' ||
              s === 'uploaded' ||
              q.data?.awaiting_publication) && (
              <button
                className="primary"
                disabled={action.isPending}
                onClick={() => action.mutate({ action: 'retry', rid })}
              >
                <RotateCw />
                Retry processing
              </button>
            )}
            <button
              className="secondary"
              disabled={action.isPending}
              onClick={() => action.mutate({ action: 'download', rid })}
            >
              <Download />
              Download PDF
            </button>
          </div>
        </section>
      )}
    </>
  )
}
