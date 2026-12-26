import { useState } from 'react'
import {
  LineChart,
  Line,
  ResponsiveContainer,
  CartesianGrid,
  XAxis,
  YAxis,
  Tooltip,
} from 'recharts'
import {
  fy,
  label,
  unit,
  format,
  scaled,
  number,
  exact,
  reason,
} from './format'
import { segments } from './series'
function Chart({ points }) {
  const data = points.map((p) => ({ ...p, amount: Number(scaled(p)) }))
  return (
    <div className="plot">
      <ResponsiveContainer width="100%" height={195}>
        <LineChart
          data={data}
          margin={{ right: 22, top: 12, bottom: 0, left: 0 }}
        >
          <CartesianGrid vertical={false} stroke="#eadfe0" />
          <XAxis
            dataKey="period"
            tickFormatter={fy}
            padding={{ left: 22, right: 15 }}
          />
          <YAxis
            width="auto"
            tickFormatter={number}
            domain={['auto', 'auto']}
            axisLine={false}
          />
          <Tooltip
            labelFormatter={fy}
            formatter={(_, __, entry) => [format(entry.payload), 'Value']}
            isAnimationActive={false}
          />
          <Line
            dataKey="amount"
            type="linear"
            stroke="#76374e"
            strokeWidth={3}
            dot={{ r: 5, fill: '#E9AE99' }}
            connectNulls={false}
            isAnimationActive={false}
          />
        </LineChart>
      </ResponsiveContainer>
    </div>
  )
}
function Trend({ id, groups }) {
  const charts = groups.filter((g) => g.length >= 2)
  return (
    <article className="paper trend">
      <h2>{label(id)}</h2>
      {!charts.length && (
        <p>A trend needs at least two consecutive, comparable years.</p>
      )}
      {groups.map((g, i) => (
        <div key={i}>
          {g.length > 1 && (
            <>
              <span className="legend">
                {unit(g[0])} {g[0].methodology_version}
              </span>
              <Chart points={g} />
            </>
          )}
          <div className="observations">
            {g.map((p) => (
              <span key={p.period} title={exact(p)}>
                {fy(p.period)} <b>{format(p)}</b>
                {p.value == null && <small>{reason(p)}</small>}
                {p.methodology_version && (
                  <small>{p.methodology_version}</small>
                )}
              </span>
            ))}
          </div>
        </div>
      ))}
    </article>
  )
}
export default function Trends({ data: { limitations = [], ...data } }) {
  const [start, setStart] = useState('')
  const periods = [
    ...new Set(
      Object.values(data)
        .flat(2)
        .map((p) => p.period)
        .filter(Boolean),
    ),
  ].sort()
  if (!periods.length)
    return (
      <div className="paper no-data">
        No historical observations for this report.
      </div>
    )
  return (
    <>
      <div className="trend-controls">
        <p>Lines connect comparable observations within this report only.</p>
        {periods.length > 1 && (
          <label>
            From{' '}
            <select value={start} onChange={(e) => setStart(e.target.value)}>
              {periods.map((y, i) => (
                <option value={i ? y : ''} key={y}>
                  {fy(y)}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      {limitations.map((message) => (
        <div className="muted mb-4" key={message}>
          {message}
        </div>
      ))}
      <div className="charts">
        {Object.entries(data).map(([id, s]) => (
          <Trend key={id} id={id} groups={segments(id, s, start)} />
        ))}
      </div>
    </>
  )
}
