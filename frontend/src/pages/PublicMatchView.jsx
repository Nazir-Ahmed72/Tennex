// Public Match View (M4; FR4.1, FR4.6): a published match's overlay video for anyone, read-only and
// without downloads. Statistics, event log, highlights and commentary (FR4.2-FR4.5) come with the
// 60% milestone.
import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { errorMessage } from '../api/client'
import { publicMatches } from '../api/endpoints'
import { Alert, Badge, Spinner } from '../components/ui'
import { formatDate, formatDuration } from '../lib/format'

const POLL_MS = 5000

export default function PublicMatchView() {
  const { id } = useParams()
  const [match, setMatch] = useState(null)
  const [overlay, setOverlay] = useState(null)
  const [error, setError] = useState(null)

  useEffect(() => {
    publicMatches.get(id).then(setMatch).catch((err) => setError(errorMessage(err)))
  }, [id])

  useEffect(() => {
    let alive = true
    let timer
    const check = async () => {
      try {
        const status = await publicMatches.overlayStatus(id)
        if (!alive) return
        setOverlay(status)
        if (status.state !== 'ready') timer = setTimeout(check, POLL_MS) // being prepared after publishing
      } catch (err) {
        if (alive) setError(errorMessage(err))
      }
    }
    check()
    return () => {
      alive = false
      clearTimeout(timer)
    }
  }, [id])

  if (error) {
    return (
      <div className="space-y-4">
        <Alert>{error}</Alert>
        <Link to="/public" className="btn-secondary">Back to public matches</Link>
      </div>
    )
  }
  if (!match) return <Spinner />

  return (
    <div className="space-y-6">
      <div>
        <Link to="/public" className="text-sm text-emerald-700 hover:underline">← Public matches</Link>
        <div className="mt-1 flex flex-wrap items-center gap-3">
          <h1 className="text-2xl font-semibold">{match.title}</h1>
          <Badge tone="violet">Public</Badge>
        </div>
        <p className="text-slate-700">{match.player1_name} vs {match.player2_name}</p>
        <p className="mt-1 text-xs text-slate-500">
          Published {formatDate(match.published_at || match.created_at)}
          {match.duration_s ? ` · ${formatDuration(match.duration_s)}` : ''}
        </p>
      </div>
      <div className="card space-y-3">
        {!overlay && <Spinner label="Loading the video" />}
        {overlay && overlay.state !== 'ready' && (
          <Alert tone="blue">The video for this match is being prepared. It appears here in a few minutes.</Alert>
        )}
        {overlay?.state === 'ready' && (
          <video className="aspect-video w-full rounded-md bg-black" src={publicMatches.overlayUrl(id)} controls
                 controlsList="nodownload" onContextMenu={(e) => e.preventDefault()} preload="metadata">
            Your browser cannot play this video.
          </video>
        )}
        <p className="text-xs text-slate-500">
          Green: the tracked ball. Rings: bounces (yellow in, red out). Boxes: the two players. Corner: court map.
        </p>
      </div>
    </div>
  )
}
