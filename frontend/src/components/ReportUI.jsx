import { Link } from 'react-router-dom'
import * as Menu from '@radix-ui/react-dropdown-menu'
import { useState } from 'react'
import {
  Download,
  Trash2,
  RotateCw,
  Ellipsis,
  ArrowUpRight,
  Upload,
  AlertCircle,
} from 'lucide-react'
import { Modal, Content } from './ui/dialog'
import { useAction, message, states } from '../lib/reports'
export function UploadLink() {
  return (
    <Link className="primary" to="/reports/upload">
      <Upload />
      Upload report
    </Link>
  )
}
export function Feedback({ query }) {
  if (query.isPaused)
    return (
      <div className="problem" role="status">
        You’re offline. Reconnect to refresh this information.
      </div>
    )
  if (query.error)
    return (
      <div className="problem" role="alert">
        <AlertCircle />
        {query.error.response
          ? message(query.error)
          : 'Connection interrupted. Check your connection and try again.'}
        <button onClick={() => query.refetch()} disabled={query.isFetching}>
          Try again
        </button>
      </div>
    )
  if (query.isPending)
    return (
      <div role="status" className="skeleton">
        <span className="sr-only">Loading reports</span>
      </div>
    )
}
export function Badge({ status }) {
  return (
    <span className={'badge ' + status}>{states[status] || 'Unknown'}</span>
  )
}
export function Actions({ row }) {
  const [confirm, show] = useState(false)
  const mutation = useAction()
  const rid = row.report_id
  const perform = (action) => {
    if (!mutation.isPending)
      mutation.mutate({ action, rid }, { onSettled: () => show(false) })
  }
  return (
    <>
      <Menu.Root>
        <Menu.Trigger
          disabled={mutation.isPending}
          className="more"
          aria-label={
            'Actions for ' + row.company_name + ' ' + row.reporting_period
          }
        >
          <Ellipsis />
        </Menu.Trigger>
        <Menu.Portal>
          <Menu.Content
            className="account actions-list"
            align="end"
            sideOffset={5}
          >
            <Menu.Item asChild>
              <Link to={'/reports/' + rid}>
                <ArrowUpRight />
                View details
              </Link>
            </Menu.Item>
            <Menu.Item onSelect={() => perform('download')}>
              <Download />
              Download PDF
            </Menu.Item>
            {['uploaded', 'failed'].includes(row.processing_status) && (
              <Menu.Item onSelect={() => perform('retry')}>
                <RotateCw />
                Retry processing
              </Menu.Item>
            )}
            <Menu.Item className="danger" onSelect={() => show(true)}>
              <Trash2 />
              Delete report
            </Menu.Item>
          </Menu.Content>
        </Menu.Portal>
      </Menu.Root>
      <Modal
        open={confirm}
        onOpenChange={(value) => {
          if (!mutation.isPending) show(value)
        }}
      >
        <Content
          title="Delete report?"
          description={
            'Remove ' +
            row.company_name +
            ' · ' +
            row.reporting_period +
            ' and its PDF from your account? This cannot be undone.'
          }
        >
          <div className="flex justify-end gap-3">
            <button disabled={mutation.isPending} onClick={() => show(false)}>
              Cancel
            </button>
            <button
              disabled={mutation.isPending}
              className="primary destroy"
              onClick={() => perform('delete')}
            >
              {mutation.isPending ? 'Deleting…' : 'Delete report'}
            </button>
          </div>
        </Content>
      </Modal>
    </>
  )
}
