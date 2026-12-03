// Tournaments (M13; FR13.1-FR13.5), for Tournament Organizers only (SEC-2).
// Left: the organizer's tournaments with their match counts, the "Other matches" group and the
// form to create a tournament. Right: the selected tournament's matches by round, with search and
// round/status filters, and "Upload to this tournament".
import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { errorMessage } from '../api/client'
import { tournaments as api } from '../api/endpoints'
import { MatchFilters, MatchTable } from '../components/MatchTable'
import { Alert, Field, Spinner } from '../components/ui'
import { usePolling } from '../lib/usePolling'

const OTHER = 'other'

function CreateTournament({ onCreated }) {
  const [form, setForm] = useState({ name: '', start_date: '', end_date: '', venue: '' })
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value })

  async function submit(e) {
    e.preventDefault()
    if (form.start_date && form.end_date && form.end_date < form.start_date) {
      setError('The end date cannot be before the start date')
      return
    }
    setBusy(true)
    setError(null)
    try {
      const created = await api.create({
        name: form.name, venue: form.venue || null,
        start_date: form.start_date || null, end_date: form.end_date || null,
      })
      setForm({ name: '', start_date: '', end_date: '', venue: '' })
      onCreated(created)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="card space-y-3" onSubmit={submit} noValidate>
      <h2 className="font-semibold">New tournament</h2>
      <Alert>{error}</Alert>
      <Field label="Name" htmlFor="t_name">
        <input id="t_name" className="input" value={form.name} onChange={set('name')} maxLength={200} required />
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Start date" htmlFor="t_start">
          <input id="t_start" type="date" className="input" value={form.start_date} onChange={set('start_date')} />
        </Field>
        <Field label="End date" htmlFor="t_end">
          <input id="t_end" type="date" className="input" min={form.start_date || undefined} value={form.end_date} onChange={set('end_date')} />
        </Field>
      </div>
      <Field label="Venue" htmlFor="t_venue">
        <input id="t_venue" className="input" value={form.venue} onChange={set('venue')} maxLength={200} />
      </Field>
      <button type="submit" className="btn-primary w-full" disabled={busy || form.name.trim().length < 2}>
        {busy ? 'Creating…' : 'Create tournament'}
      </button>
    </form>
  )
}

function dates(t) {
  if (!t.start_date && !t.end_date) return ''
  return [t.start_date, t.end_date].filter(Boolean).join(' to ')
}

export default function Tournaments() {
  const [params, setParams] = useSearchParams()
  const selected = params.get('t') || ''
  const [filters, setFilters] = useState({ q: '', round: '', status: '' })
  const list = usePolling(() => api.list(), [], 10000)
  const matchesQuery = usePolling(
    () => (!selected ? Promise.resolve(null)
      : selected === OTHER ? api.otherMatches({ q: filters.q, status: filters.status })
        : api.matches(selected, filters)),
    [selected, filters.q, filters.round, filters.status],
  )

  // Open the newest tournament the first time, so the right side is never empty without reason.
  useEffect(() => {
    if (!selected && list.data?.tournaments?.length) setParams({ t: String(list.data.tournaments[0].id) }, { replace: true })
  }, [selected, list.data, setParams])

  const current = list.data?.tournaments.find((t) => String(t.id) === selected)
  const select = (id) => {
    setFilters({ q: '', round: '', status: '' })
    setParams({ t: String(id) })
  }
  const itemClass = (active) => `flex w-full items-center justify-between rounded-md px-3 py-2 text-left text-sm ${
    active ? 'bg-emerald-800 text-white' : 'hover:bg-slate-100'}`

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">Tournaments</h1>
        <p className="text-sm text-slate-600">Your tournaments and their matches. Only you can see them.</p>
      </div>
      <Alert>{list.error}</Alert>
      <div className="grid gap-6 lg:grid-cols-[18rem_1fr]">
        <div className="space-y-4">
          <div className="card space-y-1 p-3">
            {list.data === null && <Spinner />}
            {list.data?.tournaments.length === 0 && <p className="px-3 py-2 text-sm text-slate-600">No tournaments yet.</p>}
            {list.data?.tournaments.map((t) => (
              <button key={t.id} type="button" className={itemClass(String(t.id) === selected)} onClick={() => select(t.id)}>
                <span className="truncate">{t.name}</span>
                <span className="ml-2 text-xs opacity-80">{t.match_count} {t.match_count === 1 ? 'match' : 'matches'}</span>
              </button>
            ))}
            {list.data && (
              <button type="button" className={itemClass(selected === OTHER)} onClick={() => select(OTHER)}>
                <span>Other matches</span>
                <span className="ml-2 text-xs opacity-80">{list.data.other_matches}</span>
              </button>
            )}
          </div>
          <CreateTournament onCreated={(t) => { list.refresh(); select(t.id) }} />
        </div>

        <div className="space-y-4">
          {selected && (
            <div className="flex flex-wrap items-start justify-between gap-4">
              <div>
                <h2 className="text-xl font-semibold">{selected === OTHER ? 'Other matches' : current?.name}</h2>
                <p className="text-sm text-slate-600">
                  {selected === OTHER ? 'Your matches that are not in a tournament.'
                    : [current?.venue, current && dates(current)].filter(Boolean).join(' · ')}
                </p>
              </div>
              {selected !== OTHER && (
                <Link to={`/upload?tournament=${selected}`} className="btn-primary">Upload to this tournament</Link>
              )}
            </div>
          )}
          {selected && (
            <MatchFilters filters={filters} onChange={setFilters} showRound={selected !== OTHER} showOrder={false} />
          )}
          <Alert>{matchesQuery.error}</Alert>
          {selected && matchesQuery.data === null && !matchesQuery.error && <Spinner />}
          {matchesQuery.data && (
            <MatchTable matches={matchesQuery.data} showRound={selected !== OTHER}
                        empty={selected === OTHER ? 'No matches outside tournaments.' : 'No matches in this tournament yet.'} />
          )}
          {!selected && list.data?.tournaments.length === 0 && (
            <div className="card text-slate-600">Create your first tournament on the left, then upload its matches one by one.</div>
          )}
        </div>
      </div>
    </div>
  )
}
