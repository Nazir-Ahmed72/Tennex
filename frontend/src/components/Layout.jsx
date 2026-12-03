// Page frame with the role-dependent top bar of SRS UI-2:
//   viewers (not signed in): Public Matches, Sign in, Sign up
//   registered users (general, coach, broadcaster): My Matches, Public Matches, Upload Match
//   tournament organizers: the same plus Tournaments (M13)
//   administrators: the same plus All Matches, Users & Approvals and Publish (M14, M15)
// plus the user's name with an account-type badge and Sign out.
import { Link, NavLink, Navigate, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { useAuth } from '../auth/AuthContext'
import { navItems } from '../lib/format'
import { RoleBadge } from './ui'

function NavItem({ to, children }) {
  return (
    <NavLink
      to={to}
      end={to === '/matches'}
      className={({ isActive }) =>
        `rounded-md px-3 py-2 text-sm font-medium ${isActive ? 'bg-emerald-800 text-white' : 'text-emerald-50 hover:bg-emerald-800/60'}`
      }
    >
      {children}
    </NavLink>
  )
}

export function Layout() {
  const { user, signOut } = useAuth()
  const navigate = useNavigate()
  // A deliberate sign-out forgets the current page, so the next person to sign in does not
  // land on it (only an expired session remembers where the user was).
  const signOutHere = () => {
    signOut()
    navigate('/signin', { replace: true })
  }
  return (
    <div className="min-h-screen">
      <header className="bg-emerald-900">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-2 px-4 py-3">
          <Link to={user ? '/matches' : '/public'} className="mr-4 text-lg font-bold tracking-tight text-white">
            Tennex
          </Link>
          <nav className="flex flex-wrap gap-1" aria-label="Main">
            {navItems(user?.role).map((item) => (
              <NavItem key={item.to} to={item.to}>
                {item.label}
              </NavItem>
            ))}
          </nav>
          <div className="ml-auto flex items-center gap-3 text-sm text-emerald-50">
            {user ? (
              <>
                <span>{user.full_name || user.username}</span>
                <RoleBadge role={user.role} />
                <button type="button" className="rounded-md px-3 py-2 hover:bg-emerald-800/60" onClick={signOutHere}>
                  Sign out
                </button>
              </>
            ) : (
              <>
                <Link to="/signin" className="rounded-md px-3 py-2 hover:bg-emerald-800/60">Sign in</Link>
                <Link to="/signup" className="rounded-md bg-white px-3 py-2 font-medium text-emerald-900 hover:bg-emerald-50">
                  Sign up
                </Link>
              </>
            )}
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-4 py-8">
        <Outlet />
      </main>
    </div>
  )
}

// Pages behind sign-in. `roles` limits a page to those roles; others see the SRS message (FR22.11).
export function RequireAuth({ roles, children }) {
  const { user } = useAuth()
  const location = useLocation()
  if (!user) return <Navigate to="/signin" replace state={{ from: location.pathname }} />
  if (roles && !roles.includes(user.role)) {
    return <p className="text-slate-700">You don&apos;t have permission to view this page</p>
  }
  return children
}

// The sign-in, sign-up and pending pages: centred card, link back to the public area.
export function AuthFrame({ title, children }) {
  return (
    <div className="flex min-h-screen items-center justify-center px-4 py-12">
      <div className="w-full max-w-md">
        <h1 className="mb-1 text-center text-3xl font-bold tracking-tight text-emerald-900">Tennex</h1>
        <p className="mb-8 text-center text-sm text-slate-600">Tennis match analysis from broadcast video</p>
        <div className="card">
          <h2 className="mb-6 text-xl font-semibold">{title}</h2>
          {children}
        </div>
        <p className="mt-6 text-center text-sm">
          <Link to="/public" className="text-emerald-700 hover:underline">Watch public matches without an account</Link>
        </p>
      </div>
    </div>
  )
}
