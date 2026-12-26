import { useContext, useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { BookOpen, ExternalLink } from 'lucide-react'
import { Modal, Trigger, Content } from '../../components/ui/dialog'
import { Feedback } from '../../components/ReportUI'
import {
  reportPdf,
  useReports,
  useAction,
  ReportsContext,
} from '../../lib/reports'
import { AttemptContext, pageNumber, references, sameAttempt } from './sources'
import { fy, label, reason, format, exact } from './format'

function Record({ row: r, url }) {
  const page = pageNumber(r.source_page)
  return (
    <article className="source-record">
      <h3>
        {label(r.metric_id)} · {fy(r.period)}
      </h3>
      <p>{r.original_label}</p>
      <dl>
        <div>
          <dt>Statement</dt>
          <dd>{label(r.statement_type)}</dd>
        </div>
        <div>
          <dt>Original</dt>
          <dd>
            {r.original_value != null
              ? [r.original_value, r.currency, r.original_unit]
                  .filter(Boolean)
                  .join(' ')
              : 'Unavailable'}
          </dd>
        </div>
        <div>
          <dt>Normalized</dt>
          <dd>
            {r.normalized_value != null
              ? [r.normalized_value, r.currency || r.normalized_unit].join(' ')
              : 'Unavailable'}
          </dd>
        </div>
        <div>
          <dt>Basis</dt>
          <dd>{label(r.accounting_basis || r.method)}</dd>
        </div>
        <div>
          <dt>Validation</dt>
          <dd>{label(r.validation_status)}</dd>
        </div>
        <div>
          <dt>Printed page</dt>
          <dd>{r.printed_page_number || 'Unavailable'}</dd>
        </div>
        <div>
          <dt>PDF page</dt>
          <dd>
            {page && url ? (
              <a
                target="_blank"
                rel="noopener noreferrer"
                href={url + '#page=' + page}
              >
                Open page {page} <ExternalLink size={14} />
              </a>
            ) : (
              (page ?? 'Unavailable')
            )}
          </dd>
        </div>
      </dl>
      {r.warnings?.map((warning, i) => (
        <p key={i} className="caution">
          {label(warning)}
        </p>
      ))}
    </article>
  )
}
function Records({ rows, missing, rid }) {
  const { id } = useContext(ReportsContext)
  const action = useAction()
  const file = useQuery({
    queryKey: ['reports', id, '/reports/' + rid + '/pdf'],
    queryFn: ({ signal }) => reportPdf(rid, id,signal),
    enabled: false,
    gcTime: 0,
    retry: false,
  })
  const [url, setUrl] = useState()
  useEffect(() => {
    if (!file.data) return
    const href = URL.createObjectURL(file.data)
    setUrl(href)
    return () => URL.revokeObjectURL(href)
  }, [file.data])
  return (
    <>
      <div className="source-actions">
        {url ? (
          <a
            className="secondary"
            href={url}
            download={'annual-report-' + rid + '.pdf'}
          >
            Download PDF
          </a>
        ) : (
          <button
            className="secondary"
            disabled={action.isPending || file.isFetching}
            onClick={() => action.mutate({ action: 'download', rid })}
          >
            Download PDF
          </button>
        )}
        {!url && rows.some((r) => pageNumber(r.source_page)) && (
          <button
            className="primary"
            disabled={action.isPending || file.isFetching}
            onClick={() => file.refetch()}
          >
            {file.isFetching ? 'Loading PDF…' : 'Enable page links'}
          </button>
        )}
      </div>
      {url && (
        <p role="status">
          Use a page link below. Page navigation depends on your PDF viewer.
        </p>
      )}
      {(file.isError || action.isError) && (
        <p role="alert">
          PDF unavailable. Check your connection and try again.
        </p>
      )}
      {!rows.length ? (
        <p className="caution">
          No matching source references are available for this item.
        </p>
      ) : (
        missing && (
          <p className="caution">
            Some source references could not be verified.
          </p>
        )
      )}
      {rows.map((row, i) => (
        <Record key={i} row={row} url={url} />
      ))}
    </>
  )
}
function Evidence({ point, name, summary }) {
  const rid = summary.report_id
  const q = useReports('/dashboard/reports/' + rid + '/evidence', {
    attempt_id: summary.processing_attempt_id,
  })
  const period =
    point.period || point.reporting_period || summary.overview.financial_year
  return (
    <Content
      className="evidence"
      title={name}
      description={
        fy(period) +
        ' · ' +
        (point.rule_id
          ? 'Risk assessment'
          : label(
              point.origin || (point.formula ? 'derived' : point.availability),
            ))
      }
    >
      {!point.rule_id && (
        <div className="source-value">
          <strong title={exact(point)}>{format(point)}</strong>
          {point.value == null && <p>{reason(point)}</p>}
          {point.formula && (
            <p>{point.formula.replaceAll('_', ' ').replaceAll('*', '×')}</p>
          )}
          {point.inputs?.length > 0 && (
            <p>
              Inputs ·{' '}
              {point.inputs
                .map((i) => label(i.metric_id) + ' (' + fy(i.period) + ')')
                .join(', ')}
            </p>
          )}
        </div>
      )}
      {point.rule_id && point.reason && (
        <p className="caution">{reason(point)}</p>
      )}
      <Feedback query={q} />
      {q.data &&
        !q.error &&
        (sameAttempt(summary, q.data) ? (
          <Records rid={rid} {...references(point, q.data.evidence)} />
        ) : (
          <p role="alert">
            The source records do not match this report and attempt.
          </p>
        ))}
    </Content>
  )
}
export default function Source({ point, name }) {
  const [open, setOpen] = useState(false)
  const summary = useContext(AttemptContext)
  const title = name || point.name || label(point.metric_id)
  return (
    <Modal open={open} onOpenChange={setOpen}>
      <Trigger
        className="source-link"
        aria-label={
          'View Source · ' +
          title +
          ' ' +
          fy(
            point.period ||
              point.reporting_period ||
              summary.overview.financial_year,
          )
        }
      >
        <BookOpen />
        View Source
      </Trigger>
      {open && <Evidence point={point} name={title} summary={summary} />}
    </Modal>
  )
}
