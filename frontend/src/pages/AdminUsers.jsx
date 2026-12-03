// Users & Approvals (M14; FR14.1-FR14.5), administrators only. Approve or reject sign-up requests;
// change an account's type, deactivate or reactivate it, and set a new password. The server refuses
// changes to the administrator's own account and anything that would leave no active administrator.
import { useState } from 'react'
import { errorMessage } from '../api/client'
import { admin } from '../api/endpoints'
import { useAuth } from '../auth/AuthContext'
import { Alert, Badge, RoleBadge, Spinner } from '../components/ui'
import { formatDate, ROLES, USER_STATUS } from '../lib/format'
import { usePolling } from '../lib/usePolling'

function ResetPassword({ user, onDone, onCancel }) {
  const [password, setPassword] = useState('')
  const [error, setError] = useState(null)
  async function submit(e) {
    e.preventDefault()
    try {
      await admin.resetPassword(user.id, password)
      onDone(`New password set for ${user.username}. Tell them it in person; it is not sent anywhere.`)
    } catch (err) {
      setError(errorMessage(err))
    }
  }
  return (
    <form className="mt-2 flex flex-wrap items-center gap-2" onSubmit={submit}>
      <label className="sr-only" htmlFor={`pw-${user.id}`}>New password for {user.username}</label>
      <input id={`pw-${user.id}`} type="password" autoComplete="new-password" className="input mt-0 w-56"
             placeholder="New password (8+, letters and digits)" value={password} onChange={(e) => setPassword(e.target.value)} />
      <button type="submit" className="btn-primary" disabled={password.length < 8}>Set password</button>
      <button type="button" className="btn-secondary" onClick={onCancel}>Cancel</button>
      {error && <span className="w-full text-sm text-red-700">{error}</span>}
    </form>
  )
}

export default function AdminUsers() {
  const { user: me } = useAuth()
  const [filters, setFilters] = useState({ status: 'pending', role: '', q: '' })
  const [notice, setNotice] = useState(null)
  const [actionError, setActionError] = useState(null)
  const [busyId, setBusyId] = useState(null)
  const [resetting, setResetting] = useState(null)
  const { data: users, error, refresh } = usePolling(() => admin.users(filters), [filters.status, filters.role, filters.q], 10000)
  const set = (key) => (e) => setFilters({ ...filters, [key]: e.target.value })

  async function act(u, fn, message) {
    setBusyId(u.id)
    setActionError(null)
    setNotice(null)
    try {
      await fn()
      setNotice(message)
      await refresh()
    } catch (err) {
      setActionError(errorMessage(err))
    } finally {
      setBusyId(null)
    }
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">Users &amp; approvals</h1>
        <p className="text-sm text-slate-600">Approve new accounts and manage existing ones. Oldest requests first.</p>
      </div>
      <div className="flex flex-wrap items-end gap-3">
        <div className="min-w-[14rem] flex-1">
          <label className="label" htmlFor="uq">Search</label>
          <input id="uq" type="search" className="input" placeholder="Name, username or email" value={filters.q} onChange={set('q')} />
        </div>
        <div>
          <label className="label" htmlFor="ustatus">Status</label>
          <select id="ustatus" className="input" value={filters.status} onChange={set('status')}>
            <option value="">All</option>
            {Object.entries(USER_STATUS).map(([v, s]) => <option key={v} value={v}>{s.label}</option>)}
          </select>
        </div>
        <div>
          <label className="label" htmlFor="urole">Account type</label>
          <select id="urole" className="input" value={filters.role} onChange={set('role')}>
            <option value="">All</option>
            {Object.entries(ROLES).map(([v, label]) => <option key={v} value={v}>{label}</option>)}
          </select>
        </div>
      </div>
      <Alert tone="green">{notice}</Alert>
      <Alert>{actionError || error}</Alert>
      {users === null && !error && <Spinner />}
      {users?.length === 0 && <p className="text-slate-600">No accounts match these filters.</p>}
      {users?.length > 0 && (
        <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
          <table className="min-w-full text-left text-sm">
            <thead className="bg-slate-50 text-slate-600">
              <tr>
                <th className="px-4 py-3 font-medium">Name</th>
                <th className="px-4 py-3 font-medium">Username / email</th>
                <th className="px-4 py-3 font-medium">Account type</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3 font-medium">Requested</th>
                <th className="px-4 py-3 font-medium">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {users.map((u) => {
                const self = u.id === me?.id
                const busy = busyId === u.id
                return (
                  <tr key={u.id} className="align-top">
                    <td className="px-4 py-3">
                      {u.full_name}{self && <span className="ml-1 text-xs text-slate-500">(you)</span>}
                      {u.organisation && <div className="text-xs text-slate-500">{u.organisation}</div>}
                    </td>
                    <td className="px-4 py-3">{u.username}<div className="text-xs text-slate-500">{u.email}</div></td>
                    <td className="px-4 py-3">
                      {self || u.status === 'pending' ? <RoleBadge role={u.role} /> : (
                        <select aria-label={`Account type of ${u.username}`} className="input mt-0 w-40 py-1" value={u.role} disabled={busy}
                                onChange={(e) => act(u, () => admin.changeRole(u.id, e.target.value), `${u.username} is now: ${ROLES[e.target.value]}`)}>
                          {Object.entries(ROLES).map(([v, label]) => <option key={v} value={v}>{label}</option>)}
                        </select>
                      )}
                    </td>
                    <td className="px-4 py-3"><Badge tone={USER_STATUS[u.status]?.tone}>{USER_STATUS[u.status]?.label || u.status}</Badge></td>
                    <td className="px-4 py-3 text-slate-600">{formatDate(u.created_at)}</td>
                    <td className="px-4 py-3">
                      <div className="flex flex-wrap gap-2">
                        {u.status === 'pending' && (
                          <>
                            <button type="button" className="btn-primary" disabled={busy}
                                    onClick={() => act(u, () => admin.approve(u.id), `${u.username} approved`)}>Approve</button>
                            <button type="button" className="btn-secondary" disabled={busy}
                                    onClick={() => act(u, () => admin.reject(u.id), `${u.username} rejected`)}>Reject</button>
                          </>
                        )}
                        {u.status === 'active' && !self && (
                          <button type="button" className="btn-secondary" disabled={busy}
                                  onClick={() => window.confirm(`Deactivate ${u.username}? They will not be able to sign in.`)
                                    && act(u, () => admin.deactivate(u.id), `${u.username} deactivated`)}>Deactivate</button>
                        )}
                        {u.status === 'deactivated' && (
                          <button type="button" className="btn-secondary" disabled={busy}
                                  onClick={() => act(u, () => admin.reactivate(u.id), `${u.username} reactivated`)}>Reactivate</button>
                        )}
                        {u.status !== 'pending' && u.status !== 'rejected' && resetting !== u.id && (
                          <button type="button" className="btn-secondary" disabled={busy} onClick={() => setResetting(u.id)}>Reset password</button>
                        )}
                      </div>
                      {resetting === u.id && (
                        <ResetPassword user={u} onCancel={() => setResetting(null)}
                                       onDone={(msg) => { setResetting(null); setNotice(msg) }} />
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
