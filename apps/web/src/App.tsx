import { AdminApp } from "./admin/AdminApp";
import { TopBar, useAuth } from "./auth";
import { Link, usePath } from "./router";
import { UserApp } from "./user/UserApp";

/** "/" is the everyday dashboard; "/admin" is for admins only (the API enforces it too). */
export default function App() {
  const path = usePath();
  const { isAdmin } = useAuth();
  if (path !== "/admin" && !path.startsWith("/admin/")) return <UserApp />;
  if (isAdmin) return <AdminApp section={path.split("/")[2] ?? ""} />;
  return (
    <div className="app">
      <TopBar area="user" />
      <main className="state state-empty"><strong>This page is for admins</strong>
        <span className="muted">Your account doesn't have admin access.</span>
        <Link className="btn" to="/">Go to my stocks</Link></main>
    </div>
  );
}
