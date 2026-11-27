import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { ApiError, api, type Me } from "./api/client";

interface AuthState {
  me: Me | null;
  isAdmin: boolean;
  signOut: () => Promise<void>;
}

const AuthContext = createContext<AuthState>({ me: null, isAdmin: false, signOut: async () => {} });

export const useAuth = () => useContext(AuthContext);

function SignIn({ onSignedIn }: { onSignedIn: () => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.login(email, password);
      setPassword("");
      onSignedIn();
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="signin-wrap">
      <form className="card signin" onSubmit={(e) => { e.preventDefault(); void submit(); }} aria-labelledby="si-title">
        <div className="brand"><img src="/favicon.svg" alt="" width={22} height={22} /><span>FinSight AI</span></div>
        <h1 id="si-title">Sign in</h1>
        <label>Email<input type="email" autoComplete="username" required value={email}
          onChange={(e) => setEmail(e.target.value)} /></label>
        <label>Password<input type="password" autoComplete="current-password" required value={password}
          onChange={(e) => setPassword(e.target.value)} /></label>
        {error && <p className="small bad-text" role="alert">{error}</p>}
        <button className="btn" type="submit" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
        <p className="muted small">Accounts are created by the server admin with <code>finsight-users create</code>.
          Educational research and paper trading only.</p>
      </form>
    </div>
  );
}

export function AuthGate({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [error, setError] = useState<ApiError | null>(null);

  const refresh = useCallback(() => {
    api.me().then((m) => { setMe(m); setError(null); }, (e) => setError(e as ApiError));
  }, []);

  useEffect(() => {
    refresh();
    const onUnauthorized = () => setMe((m) => (m && m.auth === "required" ? { ...m, user: null } : m));
    window.addEventListener("finsight:unauthorized", onUnauthorized);
    return () => window.removeEventListener("finsight:unauthorized", onUnauthorized);
  }, [refresh]);

  const signOut = useCallback(async () => {
    try { await api.logout(); } finally { refresh(); }
  }, [refresh]);

  if (error) {
    return <div className="signin-wrap"><div className="card state state-error" role="alert">
      <strong>Can't reach the FinSight API</strong><p>{error.message}</p>
      <button className="btn" onClick={refresh}>Try again</button></div></div>;
  }
  if (!me) return <div className="signin-wrap"><div className="state state-loading"><span className="spinner" />Loading…</div></div>;
  if (me.auth === "required" && !me.user) return <SignIn onSignedIn={refresh} />;
  return (
    <AuthContext.Provider value={{ me, isAdmin: me.user?.role === "admin", signOut }}>
      {children}
    </AuthContext.Provider>
  );
}

export function UserMenu() {
  const { me, signOut } = useAuth();
  if (!me?.user || me.auth === "disabled") {
    return <span className="badge" title="FINSIGHT_AUTH=disabled: local development only">Local mode</span>;
  }
  return (
    <span className="user-menu">
      <span className="muted small">{me.user.email} · {me.user.role}</span>
      <button className="link small" onClick={() => void signOut()}>Sign out</button>
    </span>
  );
}
