// FR1.1-FR1.3: sign in with username or email. A pending account goes to the Pending notice.
import { useState } from 'react'
import { Link, Navigate, useLocation, useNavigate } from 'react-router-dom'
import { errorCode, errorMessage } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { AuthFrame } from '../components/Layout'
import { Alert, Field } from '../components/ui'
import { landingPage } from '../lib/format'

export default function SignIn() {
  const { user, signIn, notice, clearNotice } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const [login, setLogin] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)

  if (user) return <Navigate to={landingPage(location.state?.from, user.role)} replace />

  async function submit(e) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    clearNotice()
    try {
      const signedIn = await signIn(login.trim(), password)
      navigate(landingPage(location.state?.from, signedIn.role), { replace: true })
    } catch (err) {
      if (errorCode(err) === 'account_pending') navigate('/pending')
      else setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <AuthFrame title="Sign in">
      <form className="space-y-4" onSubmit={submit} noValidate>
        <Alert tone="amber">{notice}</Alert>
        <Alert>{error}</Alert>
        <Field label="Username or email" htmlFor="login">
          <input id="login" className="input" autoComplete="username" value={login}
                 onChange={(e) => setLogin(e.target.value)} required />
        </Field>
        <Field label="Password" htmlFor="password">
          <input id="password" type="password" className="input" autoComplete="current-password"
                 value={password} onChange={(e) => setPassword(e.target.value)} required />
        </Field>
        <button type="submit" className="btn-primary w-full" disabled={busy || !login || !password}>
          {busy ? 'Signing in…' : 'Sign in'}
        </button>
      </form>
      <p className="mt-6 text-center text-sm text-slate-600">
        No account yet?{' '}
        <Link to="/signup" className="font-medium text-emerald-700 hover:underline">
          Sign up
        </Link>
      </p>
    </AuthFrame>
  )
}
