// FR14.1-FR14.3: administrators approve or reject pending accounts.
import { useCallback, useEffect, useState } from 'react'
import { errorMessage } from '../api/client'
import { admin } from '../api/endpoints'
import { Alert, Badge, RoleBadge, Spinner } from '../components/ui'
import { formatDate } from '../lib/format'

const FILTERS = [
  { value: 'pending', label: 'Waiting for approval' },
  { value: '', label: 'All accounts' },
]

const STATUS_TONE = { pending: 'amber', active: 'green', rejected: 'red', deactivated: 'slate' }

export default function AdminUsers() {
  const [filter, setFilter] = useState('pending')
  const [users, setUsers] = useState(null)
  const [error, setError] = useState(null)
  const [busyId, setBusyId] = useState(null)

  const load = useCallback(async () => {
    setError(null)
    try {
      setUsers(await admin.users(filter || undefined))
    } catch (err) {
      setError(errorMessage(err))
    }
  }, [filter])

  useEffect(() => {
    setUsers(null)
    load()
  }, [load])

  async function decide(id, action) {
    setBusyId(id)
    try {
      await (action === 'approve' ? admin.approve(id) : admin.reject(id))
      await load()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusyId(null)
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <h1 className="text-2xl font-semibold">Account approvals</h1>
        <select className="input w-auto" value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Show">
          {FILTERS.map((f) => (
            <option key={f.value} value={f.value}>
              {f.label}
            </option>
          ))}
        </select>
      </div>
      <Alert>{error}</Alert>
      {users === null && !error && <Spinner />}
      {users?.length === 0 && <p className="text-slate-600">No accounts to show.</p>}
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
                <th className="px-4 py-3" />
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {users.map((u) => (
                <tr key={u.id}>
                  <td className="px-4 py-3">
                    {u.full_name}
                    {u.organisation && <div className="text-xs text-slate-500">{u.organisation}</div>}
                  </td>
                  <td className="px-4 py-3">
                    {u.username}
                    <div className="text-xs text-slate-500">{u.email}</div>
                  </td>
                  <td className="px-4 py-3"><RoleBadge role={u.role} /></td>
                  <td className="px-4 py-3"><Badge tone={STATUS_TONE[u.status]}>{u.status}</Badge></td>
                  <td className="px-4 py-3 text-slate-600">{formatDate(u.created_at)}</td>
                  <td className="px-4 py-3 text-right">
                    {u.status === 'pending' && (
                      <div className="flex justify-end gap-2">
                        <button type="button" className="btn-primary" disabled={busyId === u.id}
                                onClick={() => decide(u.id, 'approve')}>
                          Approve
                        </button>
                        <button type="button" className="btn-secondary" disabled={busyId === u.id}
                                onClick={() => decide(u.id, 'reject')}>
                          Reject
                        </button>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
