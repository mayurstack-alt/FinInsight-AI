import { useState, useRef } from 'react'
import { NavLink, useLocation, Link, useNavigate } from 'react-router-dom'
import * as Menu from '@radix-ui/react-dropdown-menu'
import {
  LayoutDashboard,
  Upload,
  Files,
  Settings,
  PanelLeft,
  Menu as Bars,
  LogOut,
  ChevronDown,
} from 'lucide-react'
import { Brand, Loading, Failure } from '../components/Shared'
import { useQuery } from '@tanstack/react-query'
import { api } from '../lib/api'
import SettingsPage from './SettingsPage'
import Avatar from '../components/Avatar'
import { Modal, Trigger, Content } from '../components/ui/dialog'
import { supabase } from '../lib/supabase'
import Reports from './Reports'
import './reports.css'
const links = [
  ['/dashboard', 'Dashboard', LayoutDashboard],
  ['/reports/upload', 'Upload report', Upload],
  ['/reports', 'My reports', Files],
  ['/settings', 'Settings', Settings],
]
export default function Protected({ id }) {
  const profile = useQuery({
    queryKey: ['profile', id],
    queryFn: async ({ signal }) => {
      const { data } = await api.get('/users/me', { signal, ownerId: id })
      if (data.id !== id) throw new Error()
      return data
    },
  })
  if (profile.isPaused && !profile.data)
    return <Failure>You’re offline. Reconnect to load your profile.</Failure>
  if (profile.isPending) return <Loading />
  if (
    profile.isError &&
    (!profile.data || [401, 403, 404].includes(profile.error.response?.status))
  )
    return (
      <Failure onRetry={profile.refetch}>
        We couldn’t verify your account. Check your connection and try again.
      </Failure>
    )
  return (
    <Workspace
      user={profile.data}
      stale={profile.isError || profile.isPaused}
    />
  )
}
function Workspace({ user, stale }) {
  const [small, collapse] = useState(false)
  const [open, toggle] = useState(false)
  const [error, setError] = useState(false)
  const navigate = useNavigate()
  const path = useLocation().pathname
  const dirty = useRef(false)
  const [, title] = links.find(([url]) => url === path) || [
    null,
    path.endsWith('/analysis') ? 'Financial analysis' : 'Report details',
  ]
  const name = user.full_name || user.email || 'Account'
  async function logout() {
    if (
      dirty.current &&
      !window.confirm('Discard unsaved profile changes and sign out?')
    )
      return
    sessionStorage.setItem('signedOut', 'yes')
    try {
      const { error } = await supabase.auth.signOut({ scope: 'local' })
      if (error) throw error
      dirty.current = false
      navigate('/', { replace: true })
    } catch {
      sessionStorage.removeItem('signedOut')
      setError(true)
    }
  }
  const nav = (
    <nav aria-label="Workspace">
      {links.map(([url, label, Symbol]) => (
        <NavLink
          key={url}
          to={url}
          end
          title={label}
          aria-label={label}
          onClick={() => toggle(false)}
          className={({ isActive }) =>
            isActive ||
            (url === '/reports' &&
              path.startsWith('/reports/') &&
              path !== '/reports/upload')
              ? 'selected'
              : ''
          }
        >
          <Symbol size={20} />
          <span>{label}</span>
        </NavLink>
      ))}
    </nav>
  )
  return (
    <div className={'workspace ' + (small ? 'compact' : '')}>
      <aside>
        <Brand />
        {nav}
        <Link to="/settings" className="side-profile" aria-label="My profile">
          <Avatar user={user} />
          <span className="truncate">{name}</span>
        </Link>
      </aside>
      <div className="min-w-0 flex-1">
        <header>
          <button
            className="hidden md:block"
            aria-label="Toggle sidebar"
            aria-expanded={!small}
            onClick={() => collapse(!small)}
          >
            <PanelLeft />
          </button>
          <Modal open={open} onOpenChange={toggle}>
            <Trigger className="md:hidden" aria-label="Open navigation">
              <Bars />
            </Trigger>
            <Content
              title="FinInsight AI"
              description="Workspace"
              className="drawer"
            >
              {nav}
            </Content>
          </Modal>
          <strong>{title}</strong>
          <Menu.Root>
            <Menu.Trigger
              className="ml-auto flex items-center gap-2"
              aria-label="Account menu"
            >
              <Avatar user={user} />
              <ChevronDown size={16} />
            </Menu.Trigger>
            <Menu.Portal>
              <Menu.Content className="account" align="end" sideOffset={12}>
                <Menu.Label className="flex items-center gap-2 p-3">
                  <Avatar user={user} />
                  <span className="truncate">{name}</span>
                </Menu.Label>
                <Menu.Item asChild>
                  <Link to="/settings">
                    <Settings size={18} />
                    Profile and settings
                  </Link>
                </Menu.Item>
                <Menu.Item onSelect={logout}>
                  <LogOut size={18} />
                  Sign out
                </Menu.Item>
              </Menu.Content>
            </Menu.Portal>
          </Menu.Root>
        </header>
        <main className="report-area">
          {stale && (
            <p role="alert">
              Profile refresh failed. Showing the last saved profile.
            </p>
          )}
          {error && <p role="alert">Sign out failed. Please try again.</p>}
          {path.replace(/\/$/, '') === '/settings' ? (
            <SettingsPage
              key={user.id}
              user={user}
              logout={logout}
              dirty={dirty}
            />
          ) : (
            <Reports key={user.id} user={user} />
          )}
        </main>
      </div>
    </div>
  )
}
