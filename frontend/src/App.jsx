import { useState, useEffect, lazy, Suspense } from 'react'
import {
  createBrowserRouter,
  RouterProvider,
  Routes,
  Route,
  Navigate,
  useLocation,
} from 'react-router-dom'
import { QueryClientProvider, QueryClient } from '@tanstack/react-query'
import { supabase } from './lib/supabase'
import { Loading, Failure } from './components/Shared'
import Landing from './pages/Landing'
const Workspace = lazy(() => import('./pages/Workspace'))
const client = new QueryClient({
  defaultOptions: {
    queries: { retry: false, staleTime: 60000 },
    // Surface network failures instead of queuing uploads or deletes offline.
    mutations: { networkMode: 'always' },
  },
})
const callback = location.pathname === '/auth/callback'
const destination = sessionStorage.getItem('returnTo')
const safeTarget =
  /^\/(dashboard|reports(?:\/[\w-]+(?:\/analysis)?)?|settings)$/.test(
    destination,
  )
    ? destination
    : '/dashboard'
async function restore() {
  if (!supabase) return null
  const code = new URLSearchParams(location.search).get('code')
  if (callback) history.replaceState(null, '', '/auth/callback')
  const { data, error } =
    callback && code
      ? await supabase.auth.exchangeCodeForSession(code)
      : await supabase.auth.getSession()
  if (error || (callback && !code)) throw new Error()
  return data.session
}
// Exchange a single-use PKCE code once, including during StrictMode remounts.
let initial
function Site() {
  const [session, setSession] = useState(undefined)
  const [expired, setExpired] = useState(false)
  const [signedOut, setSignedOut] = useState(false)
  const path = useLocation()
  useEffect(() => {
    let active = true
    let subscription
    initial ??= restore().catch(() => null)
    initial.then((first) => {
      if (!active) return
      initial = null
      if (!supabase) {
        setSession(null)
        return
      }
      setSession(first)
      let owner = first?.user.id
      subscription = supabase.auth.onAuthStateChange((event, next) => {
        if (owner && owner !== next?.user.id) client.clear()
        owner = next?.user.id
        if (event === 'SIGNED_OUT') {
          const intentional = sessionStorage.getItem('signedOut') === 'yes'
          setSignedOut(intentional)
          setExpired(!intentional)
          sessionStorage.removeItem('signedOut')
        }
        if (next) {
          setSignedOut(false)
          setExpired(false)
        }
        setSession(next)
      }).data.subscription
    })
    return () => {
      active = false
      subscription?.unsubscribe()
    }
  }, [])
  if (path.pathname === '/')
    return <Landing session={session} expired={expired} />
  if (session === undefined) return <Loading />
  if (callback && path.pathname === '/auth/callback' && !session)
    return (
      <Failure>
        Google sign-in didn’t finish. Return home and try again.
      </Failure>
    )
  if (!session)
    return (
      <Navigate
        replace
        to="/"
        state={signedOut ? null : { from: path.pathname }}
      />
    )
  return (
    <Routes>
      <Route
        path="/auth/callback"
        element={<Navigate replace to={safeTarget} />}
      />
      {[
        '/dashboard',
        '/reports/upload',
        '/reports',
        '/reports/:reportId',
        '/reports/:reportId/analysis',
        '/settings',
      ].map((url) => (
        <Route
          path={url}
          key={url}
          element={
            <Suspense fallback={<Loading />}>
              <Workspace key={session.user.id} id={session.user.id} />
            </Suspense>
          }
        />
      ))}
      <Route path="*" element={<Navigate replace to="/dashboard" />} />
    </Routes>
  )
}
const router = createBrowserRouter([
  {
    path: '*',
    element: <Site />,
    errorElement: (
      <Failure onRetry={() => location.reload()}>
        This page couldn’t load. Check your connection and reload.
      </Failure>
    ),
  },
])
export default function App() {
  return (
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  )
}
