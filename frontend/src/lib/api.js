import axios from 'axios'
import { supabase, apiBaseUrl } from './supabase'
export const api = axios.create({
  baseURL: apiBaseUrl + '/api/v1',
  timeout: 15000,
  allowAbsoluteUrls: false,
})
api.interceptors.request.use(async (config) => {
  const { data, error } = await supabase.auth.getSession()
  if (error || !data.session) throw new Error('Session unavailable')
  // A retry must never replay an earlier user's operation on another session.
  if (config.ownerId && config.ownerId !== data.session.user.id)
    throw new axios.CanceledError('Account changed')
  config.ownerId = data.session.user.id
  config.headers.Authorization = 'Bearer ' + data.session.access_token
  return config
})
let refreshing
api.interceptors.response.use(undefined, async (error) => {
  const config = error.config
  if (error.response?.status !== 401 || !config) throw error
  const {
    data: { session },
  } = await supabase.auth.getSession()
  if (!session || session.user.id !== config.ownerId || config.signal?.aborted)
    throw error
  if (config.headers.Authorization === 'Bearer ' + session.access_token) {
    if (config.retried) {
      await supabase.auth.signOut({ scope: 'local' })
      throw error
    }
    refreshing ??= supabase.auth.refreshSession().finally(() => {
      refreshing = null
    })
    const result = await refreshing
    if (result.error || !result.data.session) throw error
  }
  if (config.retried) throw error
  return api.request({ ...config, retried: true })
})
