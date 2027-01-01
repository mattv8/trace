import { useId, useRef, useState, type ChangeEvent, type DragEvent, type FormEvent } from 'react'
import { checkFile, checkSet, formatBytes, guessRole, probeFile, ROLE_WORDS, type UploadPayload, type UploadProbe, type UploadRole } from './labUpload'
import './LabUpload.css'

type Props = {
  mcuRef: string
  target: string
  flashBytes: number
  busy: boolean
  error: string
  onUpload(payload: UploadPayload): void
  onCancel(): void
}
type UploadFile = { file: File; probe: UploadProbe; role: UploadRole | null }
const roles: UploadRole[] = ['bootloader', 'partitions', 'firmware', 'flash']

export function LabUpload({ mcuRef, target, flashBytes, busy, error, onUpload, onCancel }: Props) {
  const inputRef = useRef<HTMLInputElement>(null)
  const errorId = useId()
  const generation = useRef(0)
  const [files, setFiles] = useState<UploadFile[]>([])
  const [reading, setReading] = useState(false)
  const [localError, setLocalError] = useState('')
  const uploadTarget = { target, flashBytes }
  const setError = files.length ? checkSet(files) : ''
  const rowErrors = files.map(({ probe, role }) => role ? checkFile(probe, role, uploadTarget) : '')
  const fileError = rowErrors.filter(Boolean).join(' ')
  const alert = error || localError || setError

  async function chooseFiles(chosen: File[]) {
    const current = ++generation.current
    setFiles([])
    setLocalError('')
    if (!chosen.length) { setReading(false); return }
    setReading(true)
    try {
      const next = await Promise.all(chosen.map(async file => {
        const probe = await probeFile(file)
        return { file, probe, role: guessRole(probe, uploadTarget) }
      }))
      if (current === generation.current) setFiles(next)
    } catch {
      if (current === generation.current) setLocalError('Could not read the selected files. Choose them again.')
    } finally {
      if (current === generation.current) setReading(false)
    }
  }

  function onDrop(event: DragEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!busy && !reading) void chooseFiles(Array.from(event.dataTransfer.files))
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || reading || alert || fileError || !files.length) return
    setReading(true)
    try {
      const bytes = await Promise.all(files.map(async ({ file, role }) => ({ role, bytes: new Uint8Array(await file.arrayBuffer()) })))
      const flash = bytes.find(item => item.role === 'flash')
      if (flash) onUpload({ flash: flash.bytes })
      else {
        const bootloader = bytes.find(item => item.role === 'bootloader')
        const partitions = bytes.find(item => item.role === 'partitions')
        const firmware = bytes.find(item => item.role === 'firmware')
        if (bootloader && partitions && firmware) onUpload({ bootloader: bootloader.bytes, partitions: partitions.bytes, firmware: firmware.bytes })
      }
    } catch {
      setLocalError('Could not read the selected files. Choose them again.')
    } finally {
      setReading(false)
    }
  }

  function updateRole(index: number, event: ChangeEvent<HTMLSelectElement>) {
    const role = (event.target.value || null) as UploadRole | null
    setFiles(current => current.map((file, i) => i === index ? { ...file, role } : file))
  }

  return (
    <form data-upload-for={mcuRef} className="lab-upload" noValidate onSubmit={submit} onDragOver={event => event.preventDefault()} onDrop={onDrop} aria-label={`Upload firmware for ${mcuRef} (${target})`}>
      <div className="lab-upload-picker">
        <input ref={inputRef} hidden type="file" multiple accept=".bin,application/octet-stream" disabled={busy || reading}
          onChange={event => { void chooseFiles(Array.from(event.target.files ?? [])); event.target.value = '' }} />
        <button type="button" className="btn" data-variant="secondary" aria-disabled={busy || reading} onClick={() => { if (!busy && !reading) inputRef.current?.click() }}>Choose files</button>
        <span>or drop bootloader.bin, partitions.bin and firmware.bin here, or one full flash image of {formatBytes(flashBytes)}</span>
      </div>
      {files.map(({ file, probe, role }, index) => {
        const problem = rowErrors[index]
        const description = problem ? `${errorId}-${index}` : undefined
        return <div className="lab-upload-row" data-upload-role={role ?? 'unknown'} key={`${file.name}-${file.lastModified}-${index}`}>
          <span className="mono lab-upload-name" title={file.name}>{file.name}</span>
          <select className="field-quiet" aria-label={`Type of ${file.name}`} aria-invalid={problem ? true : undefined} aria-describedby={description}
            value={role ?? ''} disabled={busy || reading} onChange={event => updateRole(index, event)}>
            {!role && <option value="">Choose type</option>}
            {roles.map(value => <option key={value} value={value}>{ROLE_WORDS[value]}</option>)}
          </select>
          <span className="num">{formatBytes(file.size)}</span>
          {problem && <span id={description} className="lab-upload-problem">{problem}</span>}
        </div>
      })}
      <span className="sr-only" role="status" aria-atomic="true">{fileError}</span>
      {alert && <p role="alert">{alert}</p>}
      <div className="lab-upload-actions">
        <button type="submit" className="btn" data-variant="primary" disabled={!files.length || Boolean(alert) || Boolean(fileError)} aria-disabled={busy || reading}>{busy ? 'Uploading…' : 'Upload'}</button>
        <button type="button" className="btn" data-variant="ghost" aria-disabled={busy || reading} onClick={() => { if (!busy && !reading) onCancel() }}>Cancel</button>
      </div>
    </form>
  )
}
