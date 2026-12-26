import { exact, format, fy, label, reason } from './format'
import Source from './Source'
function Cell({ point: p }) {
  if (!p)
    return (
      <td>
        Unavailable<small>No observation</small>
      </td>
    )
  return (
    <td title={exact(p)}>
      {format(p)}
      {p.metric_id === 'operating_profit_margin' && p.basis && (
        <small>
          {p.basis.startsWith('management_')
            ? 'Management-adjusted'
            : label(p.basis)}
        </small>
      )}
      {p.availability !== 'verified' && <small>{reason(p)}</small>}
      <Source point={p} />
    </td>
  )
}
function Section({ name, points, ratios }) {
  const years = [...new Set(points.map((p) => p.period))].sort().reverse()
  const rows = new Map()
  for (const p of points) {
    if (!rows.has(p.metric_id)) rows.set(p.metric_id, new Map())
    rows.get(p.metric_id).set(p.period, p)
  }
  return (
    <section className="paper financial-group">
      <h2>{label(name)}</h2>
      {!points.length ? (
        <p>No figures available.</p>
      ) : (
        <div
          className="sheet"
          role="region"
          aria-label={label(name)}
          tabIndex={0}
        >
          <table>
            <thead>
              <tr>
                <th>Metric</th>
                {years.map((y) => (
                  <th scope="col" key={y}>
                    {fy(y)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {Array.from(rows, ([id, row]) => {
                const p = row.values().next().value
                return (
                  <tr key={id}>
                    <th scope="row">
                      {ratios ? (
                        <details>
                          <summary>{p.name || label(id)}</summary>
                          <p>
                            {p.formula
                              ?.replaceAll('_', ' ')
                              .replaceAll('*', '×') || 'Formula unavailable'}
                          </p>
                          <p>
                            {p.interpretation || 'Interpretation unavailable'}
                          </p>
                        </details>
                      ) : (
                        label(id)
                      )}
                    </th>
                    {years.map((y) => (
                      <Cell key={y} point={row.get(y)} />
                    ))}
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}
function Groups({ data, ratios = false }) {
  if (!Object.values(data).some((group) => group.length))
    return (
      <div className="paper no-data">
        No {ratios ? 'ratios' : 'statements'} available for this report.
      </div>
    )
  return (
    <>
      {ratios && (
        <p>Expand a metric for its formula and financial interpretation.</p>
      )}
      {Object.entries(data).map(([key, group]) => (
        <Section
          key={key}
          name={key}
          ratios={ratios}
          points={
            ratios
              ? group
              : group.flatMap((y) =>
                  y.values.map((p) => ({ ...p, period: y.period })),
                )
          }
        />
      ))}
    </>
  )
}
export function Statements({ data }) {
  return <Groups data={data} />
}
export function Ratios({ data, summary }) {
  const limitation = summary.limitations.find((x) =>
    x.startsWith('Interest coverage'),
  )
  if (!limitation || !data.leverage) return <Groups data={data} ratios />
  const leverage = data.leverage.map((p) =>
    p.metric_id === 'interest_coverage' &&
    p.period === summary.overview.financial_year &&
    p.value == null
      ? { ...p, limitation }
      : p,
  )
  return <Groups data={{ ...data, leverage }} ratios />
}
