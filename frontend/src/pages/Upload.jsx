// FR6: upload a match video (MP4, at most 4 GB) with the players' names. The server queues it for
// processing; the page then opens the match status.
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { errorMessage } from '../api/client'
import { matches } from '../api/endpoints'
import { Alert, Field, ProgressBar } from '../components/ui'
import { checkVideoFile, formatBytes } from '../lib/format'

const SURFACES = [
  { value: '', label: 'Not specified' },
  { value: 'hard', label: 'Hard' },
  { value: 'clay', label: 'Clay' },
  { value: 'grass', label: 'Grass' },
]

export default function Upload() {
  const navigate = useNavigate()
  const [file, setFile] = useState(null)
  const [form, setForm] = useState({ title: '', player1_name: '', player2_name: '', surface: '', best_of: '3' })
  const [error, setError] = useState(null)
  const [progress, setProgress] = useState(null) // 0..1 while uploading
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value })

  async function submit(e) {
    e.preventDefault()
    const fileProblem = checkVideoFile(file)
    if (fileProblem) {
      setError(fileProblem)
      return
    }
    const data = new FormData()
    data.append('video', file)
    Object.entries(form).forEach(([key, value]) => {
      if (value !== '') data.append(key, value.trim())
    })
    setError(null)
    setProgress(0)
    try {
      const match = await matches.upload(data, setProgress)
      navigate(`/matches/${match.id}`)
    } catch (err) {
      setError(errorMessage(err))
      setProgress(null)
    }
  }

  const uploading = progress !== null
  return (
    <div className="mx-auto max-w-2xl space-y-6">
      <h1 className="text-2xl font-semibold">Upload a match</h1>
      <form className="card space-y-5" onSubmit={submit} noValidate>
        <Alert>{error}</Alert>
        <Field label="Match video" htmlFor="video" hint="MP4 file, at most 4 GB. A clip of a few minutes processes in about 20 minutes on Colab.">
          <input id="video" type="file" accept="video/mp4,.mp4" className="input file:mr-4 file:rounded file:border-0 file:bg-emerald-50 file:px-3 file:py-1 file:text-emerald-800"
                 disabled={uploading} onChange={(e) => setFile(e.target.files?.[0] || null)} />
        </Field>
        {file && (
          <p className="text-sm text-slate-600">
            {file.name} ({formatBytes(file.size)})
          </p>
        )}
        <Field label="Title (optional)" htmlFor="title" hint="Defaults to the two player names">
          <input id="title" className="input" maxLength={200} value={form.title} onChange={set('title')} disabled={uploading} />
        </Field>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Player 1" htmlFor="player1_name">
            <input id="player1_name" className="input" minLength={2} maxLength={60} value={form.player1_name}
                   onChange={set('player1_name')} disabled={uploading} required />
          </Field>
          <Field label="Player 2" htmlFor="player2_name">
            <input id="player2_name" className="input" minLength={2} maxLength={60} value={form.player2_name}
                   onChange={set('player2_name')} disabled={uploading} required />
          </Field>
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Surface" htmlFor="surface">
            <select id="surface" className="input" value={form.surface} onChange={set('surface')} disabled={uploading}>
              {SURFACES.map((s) => (
                <option key={s.value} value={s.value}>
                  {s.label}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Match format" htmlFor="best_of">
            <select id="best_of" className="input" value={form.best_of} onChange={set('best_of')} disabled={uploading}>
              <option value="3">Best of 3 sets</option>
              <option value="5">Best of 5 sets</option>
            </select>
          </Field>
        </div>
        {uploading && <ProgressBar value={progress} label={progress < 1 ? 'Uploading' : 'Checking the video'} />}
        <button type="submit" className="btn-primary w-full" disabled={uploading || !file || !form.player1_name || !form.player2_name}>
          {uploading ? 'Uploading…' : 'Upload and process'}
        </button>
      </form>
    </div>
  )
}
