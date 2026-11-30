import { useState } from "react";
import { api } from "../../api";
import { Logo } from "../../components/Nav";

export default function Login({ onDone }: { onDone: () => void }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.login(password);
      onDone();
    } catch (e) {
      setError((e as Error).message === "401" || (e as Error).message === "wrong password" ? "Wrong password." : (e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login-page">
      <form className="login-card" onSubmit={submit}>
        <Logo />
        <h2>Sign in</h2>
        <p className="muted">This platform holds leads, drafts and sending controls, so it is password protected.</p>
        <input type="password" autoComplete="current-password" placeholder="Password" value={password}
          onChange={(e) => setPassword(e.target.value)} aria-label="Password" autoFocus />
        <button className="btn blue" disabled={!password || busy}>{busy ? "Signing in…" : "Sign in"}</button>
        {error ? <p className="notice bad">{error}</p> : null}
      </form>
    </div>
  );
}
