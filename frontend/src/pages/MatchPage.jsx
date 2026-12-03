// One match: live processing status while it runs (FR7, FR17.16), then the overlay video
// (ball, bounces, court and players drawn on the match; CI-6). Score and events come in the 60%
// milestone.
import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { errorMessage } from '../api/client'
import { matches, overlayUrl } from '../api/endpoints'
import { Alert, Badge, ProgressBar, Spinner, StatusBadge } from '../components/ui'
import { STAGES, VISIBILITY, formatDate, formatDuration, roundLabel, stageStates } from '../lib/format'
import { useMatchStatus } from '../lib/useMatchStatus'

const OVERLAY_POLL_MS = 4000

function StageList({ stage, matchStatus }) {
  const states = stageStates(stage, matchStatus)
  const marks = { done: '✓', current: '…', pending: '' }
  const words = { done: 'done', current: 'in progress', pending: 'waiting' }
  return (
    <ol className="space-y-2">
      {STAGES.map((s, i) => (
        <li key={s.key} className="flex items-center gap-3 text-sm">
          <span
            className={`flex h-6 w-6 items-center justify-center rounded-full text-xs font-bold ${
              states[i] === 'done' ? 'bg-emerald-600 text-white'
                : states[i] === 'current' ? 'bg-blue-600 text-white' : 'bg-slate-200 text-slate-500'
            }`}
            aria-hidden="true"
          >
            {marks[states[i]] || i + 1}
          </span>
          <span className={states[i] === 'pending' ? 'text-slate-500' : 'text-slate-900'}>{s.label}</span>
          <span className="sr-only">({words[states[i]]})</span>
          {states[i] === 'current' && <span className="text-xs text-blue-700">in progress</span>}
        </li>
      ))}
    </ol>
  )
}

function ProcessingPanel({ match, live, liveError, onRetry, retrying }) {
  const status = live?.status || match.status
  const failed = status === 'failed'
  return (
    <div className="card space-y-6">
      <div>
        <h2 className="mb-1 text-lg font-semibold">Processing</h2>
        <p className="text-sm text-slate-700">{live?.message || 'Connecting…'}</p>
      </div>
      {!failed && <ProgressBar value={live?.progress ?? match.progress} label="Overall progress" />}
      <StageList stage={live?.stage} matchStatus={status} />
      {failed && (
        <div className="space-y-3">
          <Alert>{liveError || match.error_message || 'Processing failed'}</Alert>
          <button type="button" className="btn-primary" onClick={onRetry} disabled={retrying}>
            {retrying ? 'Queuing…' : 'Try again'}
          </button>
          <p className="text-xs text-slate-500">Finished stages are kept; processing continues where it stopped.</p>
        </div>
      )}
    </div>
  )
}

function OverlayPanel({ match }) {
  const [overlay, setOverlay] = useState(null) // {state, message, can_render}
  const [src, setSrc] = useState(null)
  const [error, setError] = useState(null)
  // Ask for a render only once per visit: React runs effects twice in development, and two
  // requests at once used to start two renders that corrupted each other's file.
  const renderRequested = useRef(false)

  const check = useCallback(async () => {
    try {
      let current = await matches.overlayStatus(match.id)
      if (current.state === 'missing' && current.can_render && !renderRequested.current) {
        renderRequested.current = true
        current = await matches.renderOverlay(match.id)
      }
      setOverlay(current)
      setError(null)
    } catch (err) {
      setError(errorMessage(err))
    }
  }, [match.id])

  useEffect(() => {
    check()
  }, [check])

  useEffect(() => {
    if (overlay?.state !== 'rendering') return undefined
    const timer = setInterval(check, OVERLAY_POLL_MS)
    return () => clearInterval(timer)
  }, [overlay?.state, check])

  useEffect(() => {
    if (overlay?.state !== 'ready') return
    matches
      .mediaToken(match.id)
      .then(({ token }) => setSrc(overlayUrl(match.id, token)))
      .catch((err) => setError(errorMessage(err)))
  }, [overlay?.state, match.id])

  async function retry() {
    try {
      setOverlay(await matches.renderOverlay(match.id))
    } catch (err) {
      setError(errorMessage(err))
    }
  }

  return (
    <div className="card space-y-4">
      <div>
        <h2 className="text-lg font-semibold">Overlay video</h2>
        <p className="text-sm text-slate-600">
          The match with the tracked ball (green), bounces (rings: yellow in, red out), court lines and both
          players drawn on it, plus a court map in the corner.
        </p>
      </div>
      <Alert>{error}</Alert>
      {!overlay && !error && <Spinner label="Checking the overlay video" />}
      {overlay?.state === 'rendering' && (
        <Alert tone="blue">
          Drawing the overlay video on this PC. This takes about as long as the video itself (a 4-minute clip
          takes about 5 minutes). The video appears here when it is ready.
        </Alert>
      )}
      {overlay?.state === 'failed' && (
        <div className="space-y-3">
          <Alert>The overlay video could not be made: {overlay.message}</Alert>
          <button type="button" className="btn-primary" onClick={retry}>
            Try again
          </button>
        </div>
      )}
      {overlay?.state === 'missing' && !overlay.can_render && (
        <Alert tone="amber">This match has no tracks on this PC, so no overlay can be made.</Alert>
      )}
      {overlay?.state === 'ready' && !src && <Spinner label="Loading the video" />}
      {src && (
        <video key={src} className="aspect-video w-full rounded-md bg-black" src={src} controls preload="metadata">
          Your browser cannot play this video.
        </video>
      )}
    </div>
  )
}

export default function MatchPage() {
  const { id } = useParams()
  const navigate = useNavigate()
  const [match, setMatch] = useState(null)
  const [error, setError] = useState(null)
  const [retrying, setRetrying] = useState(false)

  const load = useCallback(async () => {
    try {
      setMatch(await matches.get(id))
      setError(null)
    } catch (err) {
      setError(errorMessage(err))
    }
  }, [id])

  useEffect(() => {
    load()
  }, [load])

  const running = match && !['completed', 'failed'].includes(match.status)
  const { status: live, error: liveError } = useMatchStatus(id, Boolean(running))

  // When the socket reports the end, reload the match once to get its final fields.
  useEffect(() => {
    if (live && ['completed', 'failed'].includes(live.status) && live.status !== match?.status) load()
  }, [live, match?.status, load])

  async function retry() {
    setRetrying(true)
    try {
      setMatch(await matches.retry(id))
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setRetrying(false)
    }
  }

  async function remove() {
    if (!window.confirm(`Delete "${match.title}" and all its files? This cannot be undone.`)) return
    try {
      await matches.remove(id)
      navigate('/matches')
    } catch (err) {
      setError(errorMessage(err))
    }
  }

  if (error && !match) {
    return (
      <div className="space-y-4">
        <Alert>{error}</Alert>
        <Link to="/matches" className="btn-secondary">Back to my matches</Link>
      </div>
    )
  }
  if (!match) return <Spinner />

  const status = live?.status || match.status
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <Link to="/matches" className="text-sm text-emerald-700 hover:underline">← My matches</Link>
          <h1 className="mt-1 text-2xl font-semibold">{match.title}</h1>
          <p className="text-slate-700">
            {match.player1_name} vs {match.player2_name}
          </p>
          {match.tournament_name && (
            <p className="text-sm text-slate-600">
              {match.tournament_name}{match.round ? ` · ${roundLabel(match.round)}` : ''}
            </p>
          )}
          <p className="mt-1 text-xs text-slate-500">
            Uploaded {formatDate(match.created_at)}
            {match.duration_s ? ` · ${formatDuration(match.duration_s)}` : ''}
            {match.width ? ` · ${match.width}×${match.height}` : ''}
            {match.fps ? ` · ${Math.round(match.fps)} fps` : ''}
          </p>
        </div>
        <div className="flex items-center gap-3">
          <StatusBadge status={status} />
          <Badge tone={VISIBILITY[match.visibility]?.tone}>{VISIBILITY[match.visibility]?.label}</Badge>
          <button type="button" className="btn-secondary" onClick={remove}>
            Delete
          </button>
        </div>
      </div>
      <Alert>{error}</Alert>
      {status === 'completed' ? (
        <OverlayPanel match={match} />
      ) : (
        <ProcessingPanel match={match} live={live} liveError={liveError} onRetry={retry} retrying={retrying} />
      )}
    </div>
  )
}
