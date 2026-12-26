import { useRef, useState } from 'react'
import { CloudUpload, FileText, X, ArrowRight, LockKeyhole } from 'lucide-react'
import { useReports, useAction, message } from '../lib/reports'
import { Feedback } from '../components/ReportUI'
const companies = ['TCS', 'Infosys', 'Wipro', 'HCLTech', 'Tech Mahindra']
const year = new Date().getFullYear()
const size = (n) =>
  (n / 1048576).toLocaleString('en', { maximumFractionDigits: 2 }) + ' MB'
export default function UploadReport() {
  const config = useReports('/reports/overview')
  const upload = useAction()
  const [file, set] = useState()
  const [problem, warn] = useState('')
  const [drag, over] = useState(false)
  const [percent, progress] = useState(null)
  const input = useRef()
  const lock = useRef(false)
  const limit = config.data?.max_pdf_size_bytes
  function choose(files) {
    if (upload.isPending) return
    const f = files[0]
    upload.reset()
    set(null)
    if (files.length !== 1) return warn('Choose one PDF at a time.')
    if (!/\.pdf$/i.test(f.name) || f.type !== 'application/pdf' || !f.size)
      return warn('Choose a non-empty PDF file.')
    if (f.size > limit)
      return warn('Your PDF exceeds the ' + size(limit) + ' limit.')
    warn('')
    set(f)
  }
  function submit(e) {
    e.preventDefault()
    if (!file || lock.current) return
    const form = new FormData(e.currentTarget)
    form.set('file', file)
    lock.current = true
    progress(null)
    upload.mutate(
      { action: 'upload', form, progress },
      {
        onSettled: () => {
          lock.current = false
        },
      },
    )
  }
  return (
    <div className="upload-page">
      <h1>Upload report</h1>
      <p>Choose a company and its annual report to begin processing.</p>
      <Feedback query={config} />
      {config.data && !config.error && (
        <form className="paper" onSubmit={submit}>
          <fieldset disabled={upload.isPending}>
            <legend>Annual report PDF</legend>
            <input
              ref={input}
              type="file"
              aria-label="Annual report PDF"
              hidden
              accept=".pdf,application/pdf"
              onChange={(e) => {
                if (e.target.files.length) choose(e.target.files)
                e.target.value = ''
              }}
            />
            <div
              className={'drop ' + (drag ? 'drag' : '')}
              onDragOver={(e) => {
                e.preventDefault()
                over(true)
              }}
              onDragLeave={() => over(false)}
              onDrop={(e) => {
                e.preventDefault()
                over(false)
                choose(e.dataTransfer.files)
              }}
            >
              {file ? (
                <>
                  <FileText />
                  <strong>{file.name}</strong>
                  {size(file)}
                  <button
                    type="button"
                    onClick={() => {
                      set(null)
                      upload.reset()
                    }}
                  >
                    <X />
                    Remove file
                  </button>
                </>
              ) : (
                <>
                  <CloudUpload />
                  <strong>Drop your PDF here</strong>
                  <span>One unlocked PDF up to {size(limit)}</span>
                  <button
                    type="button"
                    className="secondary"
                    onClick={() => input.current.click()}
                  >
                    Browse files
                  </button>
                </>
              )}
            </div>
            {problem && <p role="alert">{problem}</p>}
            <div className="fields">
              <label>
                Company
                <select name="company_name" required defaultValue="">
                  <option value="" disabled>
                    Select company
                  </option>
                  {companies.map((c) => (
                    <option key={c}>{c}</option>
                  ))}
                </select>
              </label>
              <label>
                Financial year ending
                <select name="reporting_period" required defaultValue="">
                  <option value="" disabled>
                    Select year
                  </option>
                  {Array.from({ length: year - 1899 }, (_, i) => (
                    <option key={i} value={'FY' + (year - i)}>
                      FY {year - i}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            {upload.isPending && (
              <div role="status">
                <progress
                  max="100"
                  value={percent ?? undefined}
                  aria-label="File transfer"
                />
                {percent === 100
                  ? 'Waiting for upload confirmation…'
                  : percent === null
                    ? 'Uploading…'
                    : 'Uploading ' + percent + '%'}
              </div>
            )}
            {upload.error && <p role="alert">{message(upload.error)}</p>}
            <div className="form-end">
              <span>
                <LockKeyhole />
                Private to your account
              </span>
              <button className="primary" disabled={!file || upload.isPending}>
                {upload.isPending ? 'Uploading…' : 'Upload report'}
                <ArrowRight />
              </button>
            </div>
          </fieldset>
        </form>
      )}
    </div>
  )
}
