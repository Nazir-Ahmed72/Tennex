// FR5.1: the user's own matches (an administrator sees all), newest first.
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { errorMessage } from '../api/client'
import { matches as matchesApi } from '../api/endpoints'
import { Alert, Spinner, StatusBadge } from '../components/ui'
import { formatDate, formatDuration, percent } from '../lib/format'

const REFRESH_MS = 5000 // keeps the status column current while something is processing

export default function Matches() {
  const [list, setList] = useState(null)
  const [error, setError] = useState(null)

  useEffect(() => {
    let alive = true
    async function load() {
      try {
        const data = await matchesApi.list()
        if (alive) {
          setList(data)
          setError(null)
        }
      } catch (err) {
        if (alive) setError(errorMessage(err))
      }
    }
    load()
    const timer = setInterval(load, REFRESH_MS)
    return () => {
      alive = false
      clearInterval(timer)
    }
  }, [])

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <h1 className="text-2xl font-semibold">My matches</h1>
        <Link to="/upload" className="btn-primary">
          Upload match
        </Link>
      </div>
      <Alert>{error}</Alert>
      {list === null && !error && <Spinner />}
      {list?.length === 0 && (
        <div className="card text-center text-slate-600">
          No matches yet. <Link to="/upload" className="font-medium text-emerald-700 hover:underline">Upload a match video</Link> to start.
        </div>
      )}
      {list?.length > 0 && (
        <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {list.map((m) => (
            <li key={m.id}>
              <Link to={`/matches/${m.id}`} className="card block h-full transition hover:border-emerald-400 hover:shadow">
                <div className="mb-2 flex items-start justify-between gap-2">
                  <h2 className="font-semibold leading-snug">{m.title}</h2>
                  <StatusBadge status={m.status} />
                </div>
                <p className="text-sm text-slate-700">
                  {m.player1_name || 'Player 1'} vs {m.player2_name || 'Player 2'}
                </p>
                <p className="mt-2 text-xs text-slate-500">
                  {formatDate(m.created_at)}
                  {m.duration_s ? ` · ${formatDuration(m.duration_s)}` : ''}
                </p>
                {m.status === 'processing' && (
                  <p className="mt-2 text-xs font-medium text-blue-800">Processing: {percent(m.progress)}</p>
                )}
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
