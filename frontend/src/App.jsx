// Routes per role (SRS Table 2.2, UI-2). Public pages need no account; everything else is behind
// sign-in, and the organizer and administrator pages also check the role (the server checks too).
import { Navigate, Route, Routes } from 'react-router-dom'
import { useAuth } from './auth/AuthContext'
import { Layout, RequireAuth } from './components/Layout'
import AdminPublish from './pages/AdminPublish'
import AdminUsers from './pages/AdminUsers'
import MatchPage from './pages/MatchPage'
import Matches from './pages/Matches'
import Pending from './pages/Pending'
import PublicMatches from './pages/PublicMatches'
import PublicMatchView from './pages/PublicMatchView'
import SignIn from './pages/SignIn'
import SignUp from './pages/SignUp'
import Tournaments from './pages/Tournaments'
import Upload from './pages/Upload'

const signedIn = (page) => <RequireAuth>{page}</RequireAuth>
const onlyFor = (roles, page) => <RequireAuth roles={roles}>{page}</RequireAuth>

function Home() {
  const { user } = useAuth()
  return <Navigate to={user ? '/matches' : '/public'} replace />
}

export default function App() {
  return (
    <Routes>
      <Route path="/signin" element={<SignIn />} />
      <Route path="/signup" element={<SignUp />} />
      <Route path="/pending" element={<Pending />} />
      <Route element={<Layout />}>
        <Route path="/public" element={<PublicMatches />} />
        <Route path="/public/:id" element={<PublicMatchView />} />
        <Route path="/matches" element={signedIn(<Matches scope="mine" />)} />
        <Route path="/matches/:id" element={signedIn(<MatchPage />)} />
        <Route path="/upload" element={signedIn(<Upload />)} />
        <Route path="/tournaments" element={onlyFor(['organizer'], <Tournaments />)} />
        <Route path="/admin/matches" element={onlyFor(['admin'], <Matches scope="all" />)} />
        <Route path="/admin/users" element={onlyFor(['admin'], <AdminUsers />)} />
        <Route path="/admin/publish" element={onlyFor(['admin'], <AdminPublish />)} />
      </Route>
      <Route path="*" element={<Home />} />
    </Routes>
  )
}
