import { createContext, useContext } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { api } from './api'
import { supabaseUrl } from './supabase'
import { message } from './requestMessage'
export { message }
export const ReportsContext = createContext(null)
export const states = {
  uploaded: 'Uploaded',
  pending: 'Queued',
  processing: 'Processing',
  completed: 'Completed',
  failed: 'Failed',
}
export const active = (s) => s === 'pending' || s === 'processing'
export const outcome = (s) =>
  ({
    partial: 'Partial analysis',
    available: 'Analysis available',
    unsupported: 'Unsupported report',
    insufficient_data: 'Insufficient financial data',
  })[s] || 'Analysis unavailable'
export const date = (s) =>
  new Date(s).toLocaleDateString('en-GB', {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
  })
export function useReports(path, params, poll, enabled = true) {
  const { id } = useContext(ReportsContext)
  return useQuery({
    queryKey: ['reports', id, path, params],
    enabled,
    queryFn: async ({ signal }) =>
      (await api.get(path, { params, signal, ownerId: id })).data,
    staleTime: params?.attempt_id ? 5 * 60_000 : 15000,
    refetchInterval: ({ state }) =>
      !state.error && poll?.(state.data) ? 6000 : false,
  })
}
export function useAction() {
  const { id, notify } = useContext(ReportsContext)
  const client = useQueryClient()
  const navigate = useNavigate()
  return useMutation({
    retry: false,
    gcTime: 0,
    mutationFn: async ({ action, rid, form, progress }) => {
      const path = '/reports/' + encodeURIComponent(rid)
      switch (action) {
        case 'upload':
          return (
            await api.post('/reports', form, {
              ownerId: id,
              timeout: 180000,
              onUploadProgress: ({ progress: p }) => {
                if (p != null) progress(Math.round(p * 100))
              },
            })
          ).data
        case 'retry':
          return (await api.post(path + '/retry', undefined, { ownerId: id }))
            .data
        case 'delete':
          return api.delete(path, { timeout: 45000, ownerId: id })
        case 'download': {
          const link = document.createElement('a')
          const file = await reportPdf(rid, id)
          if (!client.getQueryData(['profile', id])) return
          link.href = URL.createObjectURL(file)
          link.download = 'annual-report-' + rid + '.pdf'
          link.click()
          setTimeout(() => URL.revokeObjectURL(link.href), 60000)
          break
        }
      }
    },
    onSuccess: (data, { action, rid }) => {
      if (!client.getQueryData(['profile', id])) return
      notify(
        {
          upload: 'Report uploaded',
          retry: 'Retry requested',
          delete: 'Report deleted',
          download: 'PDF downloaded',
        }[action],
      )
      if (action === 'download') return
      if (action === 'delete') {
        client.removeQueries({
          queryKey: ['reports', id],
          predicate: (q) => q.queryKey[2].includes(rid),
        })
      } else {
        client.setQueryData(
          ['reports', id, '/reports/' + data.id, undefined],
          data,
        )
        if (action === 'retry') {
          client.removeQueries({
            queryKey: ['reports', id],
            predicate: (q) =>
              q.queryKey[2].startsWith('/dashboard/reports/' + data.id + '/'),
          })
          client.resetQueries({
            queryKey: ['reports', id, '/reports/' + rid + '/status'],
          })
        }
        navigate('/reports/' + data.id, { replace: action === 'upload' })
      }
      client.invalidateQueries({
        queryKey: ['reports', id],
        predicate: (q) =>
          ['/reports/overview', '/dashboard/recent-reports'].includes(
            q.queryKey[2],
          ),
      })
    },
    onError: (e, { action }) => {
      notify(
        action === 'download' && !e.response
          ? 'Download failed. Please try again.'
          : message(e),
        true,
      )
      if (action === 'delete')
        client.invalidateQueries({ queryKey: ['reports', id] })
    },
  })
}

export async function reportPdf(rid, ownerId, signal) {
  const { data } = await api.get(
    '/reports/' + encodeURIComponent(rid) + '/download',
    { signal, ownerId },
  )
  const url = new URL(data.signed_url)
  if (url.protocol !== 'https:' || url.origin !== new URL(supabaseUrl).origin)
    throw new Error()
  const response = await fetch(url, {
    signal,
    credentials: 'omit',
    referrerPolicy: 'no-referrer',
    redirect: 'error',
  })
  if (!response.ok) throw new Error()

  const file = await response.blob()
  if ((await file.slice(0, 5).text()) !== '%PDF-') throw new Error()
  return file.slice(0, file.size, 'application/pdf')
}
