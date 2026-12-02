// FR2.1-FR2.4: request an account. It starts Pending until an administrator approves it.
import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { errorMessage } from '../api/client'
import { auth } from '../api/endpoints'
import { AuthFrame } from '../components/Layout'
import { Alert, Field } from '../components/ui'
import { ROLES } from '../lib/format'

const SIGNUP_ROLES = ['general', 'coach', 'broadcaster', 'organizer'] // admin is never self-requested

const EMPTY = {
  full_name: '', email: '', username: '', password: '', password_confirm: '', organisation: '', role: 'general',
}

export default function SignUp() {
  const navigate = useNavigate()
  const [form, setForm] = useState(EMPTY)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value })

  async function submit(e) {
    e.preventDefault()
    if (form.password !== form.password_confirm) {
      setError('The two passwords do not match')
      return
    }
    setBusy(true)
    setError(null)
    try {
      await auth.register({ ...form, organisation: form.organisation || null })
      navigate('/pending', { state: { justRegistered: true } })
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <AuthFrame title="Create an account">
      <form className="space-y-4" onSubmit={submit} noValidate>
        <Alert>{error}</Alert>
        <Field label="Full name" htmlFor="full_name">
          <input id="full_name" className="input" value={form.full_name} onChange={set('full_name')} required />
        </Field>
        <Field label="Email" htmlFor="email">
          <input id="email" type="email" className="input" autoComplete="email" value={form.email}
                 onChange={set('email')} required />
        </Field>
        <Field label="Username" htmlFor="username" hint="Letters, digits, dot, dash or underscore; at least 3 characters">
          <input id="username" className="input" autoComplete="username" value={form.username}
                 onChange={set('username')} required />
        </Field>
        <Field label="Password" htmlFor="password" hint="At least 8 characters, with letters and digits">
          <input id="password" type="password" className="input" autoComplete="new-password"
                 value={form.password} onChange={set('password')} required />
        </Field>
        <Field label="Repeat password" htmlFor="password_confirm">
          <input id="password_confirm" type="password" className="input" autoComplete="new-password"
                 value={form.password_confirm} onChange={set('password_confirm')} required />
        </Field>
        <Field label="Organisation (optional)" htmlFor="organisation">
          <input id="organisation" className="input" value={form.organisation} onChange={set('organisation')} />
        </Field>
        <Field label="Account type" htmlFor="role">
          <select id="role" className="input" value={form.role} onChange={set('role')}>
            {SIGNUP_ROLES.map((r) => (
              <option key={r} value={r}>
                {ROLES[r]}
              </option>
            ))}
          </select>
        </Field>
        <button type="submit" className="btn-primary w-full" disabled={busy}>
          {busy ? 'Sending…' : 'Request account'}
        </button>
      </form>
      <p className="mt-6 text-center text-sm text-slate-600">
        Already have an account?{' '}
        <Link to="/signin" className="font-medium text-emerald-700 hover:underline">
          Sign in
        </Link>
      </p>
    </AuthFrame>
  )
}
