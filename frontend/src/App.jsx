import { Navigate, Route, Routes } from 'react-router-dom'
import { Layout, RequireAuth } from './components/Layout'
import AdminUsers from './pages/AdminUsers'
import MatchPage from './pages/MatchPage'
import Matches from './pages/Matches'
import Pending from './pages/Pending'
import SignIn from './pages/SignIn'
import SignUp from './pages/SignUp'
import Upload from './pages/Upload'

export default function App() {
  return (
    <Routes>
      <Route path="/signin" element={<SignIn />} />
      <Route path="/signup" element={<SignUp />} />
      <Route path="/pending" element={<Pending />} />
      <Route element={<RequireAuth><Layout /></RequireAuth>}>
        <Route path="/matches" element={<Matches />} />
        <Route path="/matches/:id" element={<MatchPage />} />
        <Route path="/upload" element={<Upload />} />
        <Route path="/admin/users" element={<RequireAuth role="admin"><AdminUsers /></RequireAuth>} />
      </Route>
      <Route path="*" element={<Navigate to="/matches" replace />} />
    </Routes>
  )
}
