import {
  ChartNoAxesColumn,
  Percent,
  Wallet,
  ChartPie,
  ArrowLeftRight,
  Landmark,
  FileQuestion,
  ChevronDown,
} from 'lucide-react'
import { Feedback } from '../../components/ReportUI'
import Source from './Source'
import { label, number, format, exact, fy, reason, scoreState } from './format'

const icons = {
  revenue: ChartNoAxesColumn,
  reported_operating_profit_margin: Percent,
  net_income: Wallet,
  return_on_equity: ChartPie,
  ocf_to_net_income: ArrowLeftRight,
  net_cash: Landmark,
}
function Score({ health: h }) {
  const { value, grade, range } = scoreState(h)
  return (
    <div className="score-face">
      <h2>Financial health</h2>
      {value != null ? (
        <>
          <div className="dial">
            <svg viewBox="0 0 200 164" aria-hidden="true">
              <path
                d="M 33 147 A 85 85 0 1 1 167 147"
                pathLength="100"
                fill="none"
                stroke="currentColor"
                color="#623f4e"
                strokeWidth="12"
                strokeLinecap="round"
              />
              <path
                d="M 33 147 A 85 85 0 1 1 167 147"
                pathLength="100"
                fill="none"
                strokeWidth="12"
                strokeLinecap="round"
                stroke="currentColor"
                strokeDasharray={value + ' 100'}
              />
            </svg>
            <strong>{number(value)}</strong>
            <span>out of 100</span>
          </div>
          <b className="grade" data-grade={grade}>
            {grade}
          </b>
        </>
      ) : (
        <>
          {range ? (
            <>
              <strong>{range}</strong>Provisional range
            </>
          ) : (
            <>
              <FileQuestion aria-hidden="true" />
              <strong>Unavailable</strong>
            </>
          )}
          <p>
            {h?.limitations?.find((x) => !x.includes('trend')) ||
              'There are too few verified financial inputs for a final grade.'}
          </p>
        </>
      )}
    </div>
  )
}
function Health({ health: h }) {
  return (
    <div className="paper health">
      <Score health={h} />
      <div className="breakdown">
        <h2>Category scores</h2>
        {h?.categories?.length ? (
          h.categories.map((c) => (
            <div className="category" key={c.category}>
              <span>{label(c.category)}</span>
              <div
                style={
                  c.score == null ? { background: 'transparent' } : undefined
                }
              >
                {c.score != null && <i style={{ width: c.score + '%' }} />}
              </div>
              <b>{number(c.score)}</b>
              <span>
                {c.weight != null
                  ? Intl.NumberFormat('en', { style: 'percent' }).format(
                      c.weight,
                    ) + ' weight'
                  : '—'}
              </span>
            </div>
          ))
        ) : (
          <p>Category scores are unavailable for this report.</p>
        )}
      </div>
      {h?.risk_cap != null && (
        <div className="cap">
          <b>Risk cap · {h.risk_cap}</b>
          {h.cap_explanations.map((x) => (
            <p key={x}>{x}</p>
          ))}
        </div>
      )}
      {h && (
        <details className="method">
          <summary>
            Scoring methodology{' '}
            <span>
              {h.methodology_version === 'it_services_v2'
                ? 'IT services · v2'
                : h.methodology_version}
            </span>
            <ChevronDown />
          </summary>
          <p>
            Category scores are out of 100. Each metric contributes points
            according to its assigned weight. Risk caps may limit the final
            score.
          </p>
          <div
            className="sheet"
            tabIndex={0}
            role="region"
            aria-label="Scoring metrics"
          >
            <table>
              <thead>
                <tr>
                  {[
                    'Metric',
                    'Value',
                    'Weight',
                    'Score',
                    'Points contributed',
                  ].map((t) => (
                    <th key={t}>{t}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {Object.entries(h.components).map(([id, c]) => (
                  <tr key={id}>
                    <th scope="row">
                      {id === 'operating_profit_margin' &&
                      c.formula?.includes('reported')
                        ? 'Reported operating profit margin'
                        : label(id)}
                    </th>
                    <td title={exact(c)}>
                      {format(c)}
                      {c.value == null && <small>{reason(c)}</small>}
                      <Source point={c} name={label(id)} />
                    </td>
                    <td>
                      {c.weight_percent != null
                        ? c.weight_percent + '%'
                        : 'Unavailable'}
                    </td>
                    <td title={c.component_score}>
                      {number(c.component_score)}
                    </td>
                    <td title={c.weighted_contribution}>
                      {number(c.weighted_contribution)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
    </div>
  )
}
function Card({ id, item }) {
  const Icon = icons[id] || ChartPie
  const {
    latest,
    previous,
    year_over_year: change,
    management_adjusted: adjusted,
  } = item
  return (
    <article className="paper kpi">
      <h3>
        <Icon />
        {label(id)}
      </h3>
      <strong title={exact(latest)}>{format(latest)}</strong>
      {latest.availability !== 'verified' && <small>{reason(latest)}</small>}
      <Source point={latest} />
      <div>
        <span>{previous ? fy(previous.period) : 'Prior period'}</span>
        <b title={exact(previous)}>
          {format(previous)}
          {previous && <Source point={previous} />}
        </b>
      </div>
      <div>
        <span>YoY change</span>
        <b title={exact(change)}>
          {change
            ? format({ currency: latest.currency, ...change }, true)
            : 'Unavailable'}
        </b>
      </div>
      {adjusted?.value != null && (
        <small title={exact(adjusted)}>
          Management-adjusted · {format(adjusted)}
          <Source point={adjusted} />
        </small>
      )}
    </article>
  )
}
export default function Overview({ summary, data, query }) {
  return (
    <>
      <Health health={summary.health} />
      <h2 className="metrics-title">
        Key indicators <span>{fy(summary.overview.financial_year)}</span>
      </h2>
      {data &&
        !query.error &&
        Object.values(data).some(
          (item) => item.latest.value != null && !item.previous,
        ) && (
          <div className="muted mb-4">
            Prior values and year-over-year changes require comparable financial
            observations.
          </div>
        )}
      <Feedback query={query} />
      {data &&
        !query.error &&
        (Object.keys(data).length ? (
          <div className="kpis">
            {Object.entries(data).map(([id, item]) => (
              <Card key={id} id={id} item={item} />
            ))}
          </div>
        ) : (
          <p>No indicators available for this report.</p>
        ))}
    </>
  )
}
