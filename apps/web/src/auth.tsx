import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { ApiError, api, type Me } from "./api/client";
import { Link, navigate } from "./router";

interface AuthState {
  me: Me | null;
  isAdmin: boolean;
  signOut: () => Promise<void>;
}

const AuthContext = createContext<AuthState>({ me: null, isAdmin: false, signOut: async () => {} });

export const useAuth = () => useContext(AuthContext);

/** Reasons the server sends back after a Google sign-in, in plain words. */
const NOTICE: Record<string, { good?: boolean; text: string }> = {
  waiting: { good: true, text: "Thanks! Your request was sent. An admin needs to approve your account, then you can sign in." },
  disabled: { text: "This account is turned off. Ask an admin to turn it back on." },
  closed: { text: "New accounts are closed right now. Ask an admin to create one for you." },
  not_linked: { text: "That Google account can't be matched to the account with this email. Sign in with your password or ask an admin." },
  not_setup: { text: "Google sign-in isn't set up on this server yet. The admin needs to add the Google keys (see docs/google-sign-in.md)." },
  cancelled: { text: "Google sign-in was cancelled." },
  expired: { text: "That sign-in took too long or was interrupted. Please try again." },
  email_unverified: { text: "Google hasn't verified the email on that account, so it can't be used here." },
  google_failed: { text: "Google sign-in didn't work. Please try again in a moment." },
};

function GoogleMark() {
  return (
    <svg width="18" height="18" viewBox="0 0 48 48" aria-hidden="true">
      <path fill="#EA4335" d="M24 9.5c3.5 0 6.7 1.2 9.2 3.6l6.9-6.9C35.9 2.4 30.5 0 24 0 14.6 0 6.5 5.4 2.6 13.2l8 6.2C12.4 13.7 17.7 9.5 24 9.5z" />
      <path fill="#4285F4" d="M47 24.6c0-1.6-.1-3.1-.4-4.6H24v9h12.9c-.6 3-2.3 5.5-4.8 7.2l7.7 6C44.4 38 47 31.8 47 24.6z" />
      <path fill="#FBBC05" d="M10.5 28.6a14.5 14.5 0 0 1 0-9.2l-8-6.2a24 24 0 0 0 0 21.6l8-6.2z" />
      <path fill="#34A853" d="M24 48c6.5 0 11.9-2.1 15.9-5.8l-7.7-6c-2.2 1.5-4.9 2.3-8.2 2.3-6.3 0-11.6-4.2-13.5-9.9l-8 6.2C6.5 42.6 14.6 48 24 48z" />
    </svg>
  );
}

function SignIn({ googleUrl, onSignedIn }: { googleUrl: string | null; onSignedIn: () => Promise<void> }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice] = useState(() => NOTICE[new URLSearchParams(window.location.search).get("signin") ?? ""]);

  useEffect(() => {
    if (window.location.search.includes("signin=")) navigate(window.location.pathname, true);
  }, []);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const who = await api.login(email, password);
      setPassword("");
      if (who.role === "admin" && window.location.pathname === "/") navigate("/admin", true);
      await onSignedIn();
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setBusy(false);
    }
  };

  const form = (
    <form className="signin-form" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
      <label>Email<input type="email" autoComplete="username" required value={email}
        onChange={(e) => setEmail(e.target.value)} /></label>
      <label>Password<input type="password" autoComplete="current-password" required value={password}
        onChange={(e) => setPassword(e.target.value)} /></label>
      {error && <p className="bad-text" role="alert">{error}</p>}
      <button className="btn" type="submit" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
    </form>
  );

  return (
    <main className="signin-wrap">
      <div className="card signin">
        <div className="brand"><img src="/favicon.svg" alt="" width={26} height={26} /><span>FinSight AI</span></div>
        <div>
          <h1>Understand your stocks</h1>
          <p className="muted">Simple charts, honest numbers and plain answers. For learning only, no real trading.</p>
        </div>
        {notice && <p className={`notice ${notice.good ? "notice-good" : "notice-warn"}`} role="status">{notice.text}</p>}
        {googleUrl ? (
          <>
            <a className="btn btn-google" href={googleUrl}><GoogleMark />Continue with Google</a>
            <details className="more"><summary>Use email and password instead</summary>{form}</details>
          </>
        ) : form}
      </div>
    </main>
  );
}

export function AuthGate({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [error, setError] = useState<ApiError | null>(null);

  const refresh = useCallback(async () => {
    try { setMe(await api.me()); setError(null); } catch (e) { setError(e as ApiError); }
  }, []);

  useEffect(() => {
    void refresh();
    const onUnauthorized = () => setMe((m) => (m && m.auth === "required" ? { ...m, user: null } : m));
    window.addEventListener("finsight:unauthorized", onUnauthorized);
    return () => window.removeEventListener("finsight:unauthorized", onUnauthorized);
  }, [refresh]);

  const signOut = useCallback(async () => {
    try { await api.logout(); } finally { navigate("/", true); await refresh(); }
  }, [refresh]);

  if (error) {
    return <div className="signin-wrap"><div className="card state state-error" role="alert">
      <strong>FinSight isn't responding</strong><p>{error.message}</p>
      <button className="btn" onClick={() => void refresh()}>Try again</button></div></div>;
  }
  if (!me) return <div className="signin-wrap"><div className="state state-loading"><span className="spinner" />Loading…</div></div>;
  if (me.auth === "required" && !me.user) return <SignIn googleUrl={me.google_url} onSignedIn={refresh} />;
  return (
    <AuthContext.Provider value={{ me, isAdmin: me.user?.role === "admin", signOut }}>
      {children}
    </AuthContext.Provider>
  );
}

/** Top bar shared by both dashboards. */
export function TopBar({ area }: { area: "user" | "admin" }) {
  const { me, isAdmin, signOut } = useAuth();
  const local = me?.auth === "disabled";
  const label = me?.user?.name || me?.user?.email || "";
  return (
    <header className="topbar">
      <Link to={area === "admin" ? "/admin" : "/"} className="brand">
        <img src="/favicon.svg" alt="" width={26} height={26} />
        <span>FinSight AI</span>{area === "admin" && <span className="area-tag">Admin</span>}
      </Link>
      <nav className="topbar-right" aria-label="Account">
        {isAdmin && <Link className="btn-quiet" to={area === "admin" ? "/" : "/admin"}>
          {area === "admin" ? "User view" : "Admin dashboard"}</Link>}
        {local ? <span className="muted small" title="Sign-in is turned off on this computer">Local mode</span> : (
          <details className="account">
            <summary aria-label={`Account: ${label}`}><span className="avatar" aria-hidden="true">{label.charAt(0).toUpperCase()}</span></summary>
            <div className="account-menu card">
              <strong>{label}</strong>
              {me?.user?.name && <span className="muted small">{me.user.email}</span>}
              <span className="muted small">{isAdmin ? "Admin account" : "Standard account"}</span>
              <button className="btn-quiet" onClick={() => void signOut()}>Sign out</button>
            </div>
          </details>
        )}
      </nav>
    </header>
  );
}
