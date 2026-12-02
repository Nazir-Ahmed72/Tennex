// FR1.3, FR2.4: the account exists but waits for an administrator.
import { Link, useLocation } from 'react-router-dom'
import { AuthFrame } from '../components/Layout'
import { Alert } from '../components/ui'

export default function Pending() {
  const { state } = useLocation()
  return (
    <AuthFrame title="Waiting for approval">
      {state?.justRegistered && <Alert tone="green">Your account request was sent.</Alert>}
      <p className="mt-4 text-sm text-slate-700">
        Your account is awaiting administrator approval. You can sign in as soon as an administrator has
        approved it.
      </p>
      <Link to="/signin" className="btn-secondary mt-6 w-full">
        Back to sign in
      </Link>
    </AuthFrame>
  )
}
