import {
  AlertTriangle,
  ShieldCheck,
  CircleHelp,
  ChevronDown,
} from 'lucide-react'
import { format, fy, label, reason } from './format'
import Source from './Source'
const states = {
  detected: AlertTriangle,
  not_detected: ShieldCheck,
  not_assessed: CircleHelp,
}
const units = {
  net_income: 'currency_unit',
  net_cash_from_operations: 'currency_unit',
  operating_cash_flow: 'currency_unit',
  latest_operating_margin: 'percent',
  prior_operating_margin: 'percent',
  revenue_growth: 'percent',
  decline_pp: 'percentage_points',
  debt_to_equity: 'times',
  interest_coverage: 'times',
  current_ratio: 'times',
}
function Figures({ title, values, currency }) {
  const entries = Object.entries(values)
  return (
    <div>
      <h4>{title}</h4>
      <dl>
        {entries.length ? (
          entries.map(([key, value]) => {
            const id = key.replace(/_(above|below)$/, '')
            const unit = id.startsWith('receivable_days_') ? 'days' : units[id]
            const text =
              key === 'debt_to_equity_above'
                ? 'Debt to equity ≥'
                : key === 'minimum_consecutive_periods'
                  ? 'Minimum periods of rising receivable days'
                  : label(key)
            return (
              <div key={key}>
                <dt>{text}</dt>
                <dd title={value ?? undefined}>
                  {format({ value, unit, currency })}
                </dd>
              </div>
            )
          })
        ) : (
          <div>
            <dt>Unavailable</dt>
          </div>
        )}
      </dl>
    </div>
  )
}
function Assessment({ item: r, currency }) {
  const Icon = states[r.state]
  const title = r.name || label(r.rule_id)
  const issues = Object.entries(r.input_issues || {})
  const adjusted = r.inputs.some((i) =>
    i.accounting_basis?.startsWith('management_'),
  )
  return (
    <details className="paper risk" data-state={r.state}>
      <summary>
        <Icon />
        <span>{title}</span>
        <b>{label(r.state)}</b>
        <ChevronDown />
      </summary>
      <div className="assessment">
        <div className="risk-meta">
          {fy(r.reporting_period)}
          {r.severity &&
            ' · ' +
              (r.state === 'detected' ? 'Severity' : 'Rule severity') +
              ' · ' +
              r.severity}
          {adjusted && ' · Management-adjusted operating profit'}
        </div>
        {r.description && <p>{r.description}</p>}
        {r.state === 'not_assessed' && (
          <div className="caution">
            {r.reason
              ? reason(r)
              : 'There is insufficient evidence to assess this risk.'}
            {issues.length > 0 && (
              <ul>
                {issues.map(([key, codes]) => {
                  const [id, period] = key.split(':')
                  return (
                    <li key={key}>
                      {label(id)} · {fy(period)} — {codes.map(label).join(', ')}
                    </li>
                  )
                })}
              </ul>
            )}
          </div>
        )}
        <div className="figures">
          <Figures
            title="Observed values"
            values={r.metric_values}
            currency={currency}
          />
          <Figures
            title="Rule thresholds"
            values={r.thresholds}
            currency={currency}
          />
        </div>
        {r.implications && (
          <p>
            <strong>Financial implications</strong> {r.implications}
          </p>
        )}
        <Source point={r} name={title} />
      </div>
    </details>
  )
}
export default function Risks({ summary, data }) {
  if (!data?.assessments?.length)
    return (
      <div className="paper no-data">
        Risk assessments are unavailable for this attempt. Risk cannot be ruled
        out.
      </div>
    )
  const distribution = Object.entries(data.detected_severity || {})
  return (
    <>
      <div className="risk-counts">
        {Object.entries(states).map(([key, Icon]) => (
          <article className="paper" key={key} data-state={key}>
            <Icon />
            <span>{label(key)}</span>
            <strong>{data.counts?.[key] ?? 'Unavailable'}</strong>
          </article>
        ))}
        <article className="paper">
          <span>Detected by severity</span>
          {distribution.length ? (
            distribution.map(([name, count]) => (
              <b key={name} data-level={name}>
                {label(name)} · {count}
              </b>
            ))
          ) : (
            <b>
              {data.counts?.detected === 0 ? 'None detected' : 'Unavailable'}
            </b>
          )}
        </article>
      </div>
      {data.counts?.not_assessed > 0 && (
        <p className="mb-4">
          Unassessed risks remain open because evidence is incomplete or
          incompatible.
        </p>
      )}
      {data.assessments.map((r) => (
        <Assessment
          key={r.rule_id}
          item={r}
          currency={summary.overview.reporting_currency}
        />
      ))}
    </>
  )
}
