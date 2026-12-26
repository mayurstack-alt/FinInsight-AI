import { useState, useEffect } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useBlocker, useBeforeUnload } from 'react-router-dom'
import { LogOut, LockKeyhole, Save } from 'lucide-react'
import Avatar from '../components/Avatar'
import { api } from '../lib/api'
import { message } from '../lib/reports'
import { changes, validAvatar } from '../lib/profile'
import './profile.css'
export default function SettingsPage({ user, logout, dirty }) {
  const [name, setName] = useState(user.full_name ?? '')
  const [url, setUrl] = useState(user.avatar_url ?? '')
  const [preview, setPreview] = useState(user.avatar_url)
  const client = useQueryClient()
  const patch = changes(user, name, url)
  const changed = Object.keys(patch).length > 0
  const invalidName = patch.full_name === '' || name.trim().length > 200
  const invalidUrl = !validAvatar(url.trim())
  const save = useMutation({
    retry: false,
    gcTime: 0,
    mutationFn: async (fields) => {
      const { data } = await api.patch('/users/me', fields, {
        ownerId: user.id,
      })
      if (data.id !== user.id) throw new Error()
      return data
    },
    onSuccess: async (data) => {
      const key = ['profile', user.id]
      await client.cancelQueries({ queryKey: key })
      if (client.getQueryData(key)) {
        client.setQueryData(key, data)
        setName(data.full_name ?? '')
        setUrl(data.avatar_url ?? '')
      }
    },
  })
  useEffect(() => {
    dirty.current = changed
    return () => {
      dirty.current = false
    }
  }, [changed, dirty])
  useBlocker(
    ({ currentLocation, nextLocation }) =>
      changed &&
      nextLocation.pathname !== currentLocation.pathname &&
      dirty.current &&
      !window.confirm('Discard unsaved profile changes?'),
  )
  useBeforeUnload((e) => {
    if (changed) {
      e.preventDefault()
      e.returnValue = true
    }
  })
  useEffect(() => {
    const timer = setTimeout(
      () => setPreview(invalidUrl ? null : url.trim()),
      450,
    )
    return () => clearTimeout(timer)
  }, [url, invalidUrl])
  function reset() {
    setName(user.full_name ?? '')
    setUrl(user.avatar_url ?? '')
    save.reset()
  }
  function submit(e) {
    e.preventDefault()
    if (changed && !save.isPending && !invalidName && !invalidUrl)
      save.mutate(patch)
  }
  return (
    <section className="profile-page">
      <h1>Profile & settings</h1>
      <p>Manage how you appear in your workspace.</p>
      <form className="paper" onSubmit={submit}>
        <div className="identity">
          <Avatar
            user={{ ...user, avatar_url: preview, full_name: name.trim() }}
            preview
          />
          <div>
            <h2>{name.trim() || 'Your profile'}</h2>
            {user.email}
          </div>
        </div>
        <fieldset disabled={save.isPending}>
          <label>
            Full name
            <input
              autoComplete="name"
              maxLength={200}
              value={name}
              aria-invalid={invalidName}
              onChange={(e) => {
                save.reset()
                setName(e.target.value)
              }}
            />
          </label>
          {invalidName && (
            <p role="alert">Enter a name of up to 200 characters.</p>
          )}
          <label>
            Email address
            <input type="email" readOnly value={user.email ?? ''} />
          </label>
          <small>
            <LockKeyhole /> Managed by your sign-in provider
          </small>
          <label>
            Avatar URL
            <input
              type="url"
              inputMode="url"
              placeholder="https://"
              maxLength={2048}
              aria-invalid={invalidUrl}
              value={url}
              onChange={(e) => {
                save.reset()
                setUrl(e.target.value)
              }}
            />
          </label>
          {invalidUrl ? (
            <p role="alert">
              Use a valid HTTPS image URL without embedded credentials.
            </p>
          ) : (
            <small>
              Use a public image link. Clear this field to return to initials.
            </small>
          )}
          {save.isError && (
            <p role="alert">
              {save.error.response
                ? message(save.error)
                : 'Could not confirm your changes. Check your connection and try again.'}
            </p>
          )}
          <div className="profile-actions">
            <span role="status">
              {save.isSuccess
                ? 'Profile saved'
                : changed
                  ? 'Unsaved changes'
                  : ''}
            </span>
            <button
              type="button"
              className="secondary"
              disabled={!changed}
              onClick={reset}
            >
              Cancel
            </button>
            <button
              className="primary"
              disabled={!changed || invalidName || invalidUrl}
            >
              <Save />
              {save.isPending ? 'Saving…' : 'Save changes'}
            </button>
          </div>
        </fieldset>
      </form>
      <div className="paper sign-out">
        <div>
          <h2>Current session</h2>
          <p>Sign out of FinInsight AI on this device.</p>
        </div>
        <button
          className="secondary"
          disabled={save.isPending}
          onClick={logout}
        >
          <LogOut />
          Sign out
        </button>
      </div>
    </section>
  )
}
