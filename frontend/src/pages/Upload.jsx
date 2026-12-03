// Upload Match (M6; FR6.1-FR6.8). Every signed-in user uploads a match video with the players'
// names; a Tournament Organizer can also put it in one of their tournaments with a round (FR6.3),
// and can upload the next match straight away (FR6.7). The server queues it for processing.
import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { errorMessage } from '../api/client'
import { matches, tournaments as tournamentsApi } from '../api/endpoints'
import { useAuth } from '../auth/AuthContext'
import { Alert, Field, ProgressBar } from '../components/ui'
import { checkVideoFile, formatBytes, ROUNDS, todayIso } from '../lib/format'

const SURFACES = [
  { value: '', label: 'Not specified' },
  { value: 'hard', label: 'Hard' },
  { value: 'clay', label: 'Clay' },
  { value: 'grass', label: 'Grass' },
]

const EMPTY = { title: '', player1_name: '', player2_name: '', match_date: '', surface: '', best_of: '3' }

export default function Upload() {
  const { user } = useAuth()
  const [params] = useSearchParams()
  const isOrganizer = user?.role === 'organizer'
  const [file, setFile] = useState(null)
  const [fileKey, setFileKey] = useState(0) // remounts the file input to clear it
  const [form, setForm] = useState(EMPTY)
  const [tournamentId, setTournamentId] = useState(params.get('tournament') || '')
  const [round, setRound] = useState('')
  const [myTournaments, setMyTournaments] = useState([])
  const [error, setError] = useState(null)
  const [progress, setProgress] = useState(null) // 0..1 while uploading
  const [uploaded, setUploaded] = useState(null) // the match just created
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value })

  useEffect(() => {
    if (!isOrganizer) return
    tournamentsApi.list().then((d) => setMyTournaments(d.tournaments)).catch((err) => setError(errorMessage(err)))
  }, [isOrganizer])

  async function submit(e) {
    e.preventDefault()
    const fileProblem = checkVideoFile(file)
    if (fileProblem) {
      setError(fileProblem)
      return
    }
    if (round && !tournamentId) {
      setError('Choose a tournament for the round')
      return
    }
    const data = new FormData()
    data.append('video', file)
    Object.entries(form).forEach(([key, value]) => {
      if (value !== '') data.append(key, value.trim())
    })
    if (tournamentId) data.append('tournament_id', tournamentId)
    if (round) data.append('round', round)
    setError(null)
    setUploaded(null)
    setProgress(0)
    try {
      setUploaded(await matches.upload(data, setProgress))
      // FR6.7: ready for the next match; the tournament stays selected for a run of uploads.
      setFile(null)
      setFileKey((k) => k + 1)
      setForm({ ...EMPTY, match_date: form.match_date, surface: form.surface, best_of: form.best_of })
      setRound('')
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setProgress(null)
    }
  }

  const uploading = progress !== null
  return (
    <div className="mx-auto max-w-2xl space-y-6">
      <h1 className="text-2xl font-semibold">Upload a match</h1>
      {uploaded && (
        <Alert tone="green">
          <span className="font-medium">{uploaded.title}</span> was uploaded and is queued for processing.{' '}
          <Link to={`/matches/${uploaded.id}`} className="font-medium underline">Follow its progress</Link>, or upload the
          next match below.
        </Alert>
      )}
      <form className="card space-y-5" onSubmit={submit} noValidate>
        <Alert>{error}</Alert>
        <Field label="Match video" htmlFor="video" hint="MP4 file, at most 4 GB. 720p or better gives the best ball tracking.">
          <input key={fileKey} id="video" type="file" accept="video/mp4,.mp4"
                 className="input file:mr-4 file:rounded file:border-0 file:bg-emerald-50 file:px-3 file:py-1 file:text-emerald-800"
                 disabled={uploading} onChange={(e) => setFile(e.target.files?.[0] || null)} />
        </Field>
        {file && <p className="text-sm text-slate-600">{file.name} ({formatBytes(file.size)})</p>}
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
        {isOrganizer && (
          <div className="grid gap-4 rounded-md border border-emerald-100 bg-emerald-50/50 p-4 sm:grid-cols-2">
            <Field label="Tournament" htmlFor="tournament" hint={myTournaments.length ? null : 'Create one on the Tournaments page'}>
              <select id="tournament" className="input" value={tournamentId} onChange={(e) => setTournamentId(e.target.value)} disabled={uploading}>
                <option value="">No tournament</option>
                {myTournaments.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
              </select>
            </Field>
            <Field label="Round" htmlFor="round">
              <select id="round" className="input" value={round} onChange={(e) => setRound(e.target.value)} disabled={uploading || !tournamentId}>
                <option value="">No round</option>
                {ROUNDS.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
              </select>
            </Field>
          </div>
        )}
        <div className="grid gap-4 sm:grid-cols-3">
          <Field label="Match date (optional)" htmlFor="match_date">
            <input id="match_date" type="date" className="input" max={todayIso()} value={form.match_date}
                   onChange={set('match_date')} disabled={uploading} />
          </Field>
          <Field label="Surface" htmlFor="surface">
            <select id="surface" className="input" value={form.surface} onChange={set('surface')} disabled={uploading}>
              {SURFACES.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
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
