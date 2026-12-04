import { BrowserRouter, Route, Routes, Navigate } from "react-router-dom";
import { AuthProvider } from "./auth";
import { Protected, PublicLayout } from "./layouts";
import { Forgot, Home, Login, Mfa, Reset, Signup, VerifyEmail } from "./pages/Auth";
import { Setup } from "./pages/Setup";
import { AdminHome, BrandHome, CreatorHome } from "./pages/Dashboards";

export default function App() {
  return (<BrowserRouter basename="/app"><AuthProvider><Routes>
    <Route element={<PublicLayout />}>
      <Route index element={<Home />} />
      <Route path="login" element={<Login />} /><Route path="signup" element={<Signup />} />
      <Route path="verify-email" element={<VerifyEmail />} /><Route path="forgot" element={<Forgot />} />
      <Route path="reset" element={<Reset />} /><Route path="setup" element={<Setup />} /><Route path="mfa" element={<Mfa />} />
    </Route>
    <Route element={<Protected role="creator" />}><Route path="creator" element={<CreatorHome />} /></Route>
    <Route element={<Protected role="brand" />}><Route path="brand" element={<BrandHome />} /></Route>
    <Route element={<Protected role="admin" />}><Route path="admin" element={<AdminHome />} /></Route>
    <Route path="*" element={<Navigate to="/" replace />} />
  </Routes></AuthProvider></BrowserRouter>);
}
