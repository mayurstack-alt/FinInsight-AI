import { LoaderCircle, TriangleAlert } from 'lucide-react'
import { Link } from 'react-router-dom'
export function Brand() {
  return (
    <Link to="/" className="brand" aria-label="FinInsight AI home">
      <img width="38" height="30" src="/mark.svg" alt="" />
      <span>
        FinInsight <b>AI</b>
      </span>
    </Link>
  )
}
export function Loading() {
  return (
    <main role="status" className="state">
      <LoaderCircle className="animate-spin" />
      Checking your session…
    </main>
  )
}
export function Failure({ children, onRetry }) {
  return (
    <main role="alert" className="state">
      <TriangleAlert />
      {children}
      {onRetry && (
        <button className="pill" onClick={onRetry}>
          Try again
        </button>
      )}
      <Link to="/" className="underline">
        Return home
      </Link>
    </main>
  )
}
export function Empty({ icon: Icon, title }) {
  return (
    <section className="empty">
      <Icon size={36} strokeWidth={1.4} />
      <h1>{title}</h1>
      <p>This page isn’t available yet.</p>
    </section>
  )
}
