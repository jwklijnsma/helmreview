import { useEffect, useRef, useState, type FormEvent, type RefObject } from "react";
import { api, AuthError } from "../api";
import { useApp } from "../store";
import { isActive } from "../types";

export function TopBar() {
  const { status: st, jobs, setJobsOpen, jobsOpen } = useApp();
  const active = jobs.filter(isActive);
  const running = active.find((j) => j.status === "running");
  return (
    <header className="topbar">
      <div className="brand">
        <img src="/favicon.svg" alt="" /> helmreview <small>{st ? "v" + st.version : ""}</small>
      </div>
      <div className="status-pills">
        {st && (
          <>
            {st.servers && st.servers.length > 0 ? (
              <ServerPicker />
            ) : (
              <span className="pill" title={st.ollama_error || st.ollama_host}>
                <span className={"dot " + (st.ollama ? "ok" : "bad")} />
                {st.ollama ? `Ollama ${st.ollama}` : "Ollama unreachable"}
              </span>
            )}
            <ModelPicker />
            <span className="pill" title="helm (lint and template)">
              <span className={"dot " + (st.helm ? "ok" : "warn")} />
              {st.helm ? "helm " + st.helm.split("+")[0] : "no helm"}
            </span>
          </>
        )}
        <button className={"pill keep jobs-pill" + (active.length ? " busy" : "")} onClick={() => setJobsOpen(!jobsOpen)} aria-expanded={jobsOpen}>
          <span className={"dot " + (running ? "run" : active.length ? "wait" : "ok")} />
          {active.length ? (running ? `${running.action === "scan" ? "Scanning" : "Fixing"} ${running.repo_name}` : "Waiting") : "Jobs"}
          {active.length > 1 && <span className="count-badge">+{active.length - 1}</span>}
        </button>
      </div>
    </header>
  );
}

/** Close a popover on a click outside it or on Escape. */
function useDismiss(open: boolean, setOpen: (v: boolean) => void, box: RefObject<HTMLDivElement | null>) {
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => box.current && !box.current.contains(e.target as Node) && setOpen(false);
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", away);
    window.addEventListener("keydown", esc);
    return () => {
      document.removeEventListener("mousedown", away);
      window.removeEventListener("keydown", esc);
    };
  }, [open, setOpen, box]);
}

/** The Ollama server (e.g. amd / nvidia) every new scan and fix runs on; click to switch. */
export function ServerPicker() {
  const { status: st, setServer } = useApp();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useDismiss(open, setOpen, box);
  if (!st) return null;
  const pick = async (name: string) => {
    setBusy(true);
    const ok = await setServer(name);
    setBusy(false);
    if (ok) setOpen(false);
  };
  const label = st.server || "default";
  return (
    <div className="model-picker" ref={box}>
      <button className="pill keep pill-button" aria-expanded={open} aria-haspopup="dialog" onClick={() => setOpen(!open)}
        title={(st.ollama ? `Ollama ${st.ollama} at ${st.ollama_host}` : st.ollama_error || "Ollama is not reachable") + "; click to switch server"}>
        <span className={"dot " + (st.ollama ? "ok" : "bad")} />
        <span className="server-name">{label}</span>
        {st.ollama ? <span className="muted">Ollama {st.ollama}</span> : <span className="muted">unreachable</span>}
        <span className="caret">▾</span>
      </button>
      {open && (
        <div className="popover" role="dialog" aria-label="AI server">
          <h3>AI server</h3>
          <p className="muted small">The Ollama server every new scan and fix runs on. Models are listed per server.</p>
          <ul className="model-list" role="listbox" aria-label="Ollama servers">
            {st.servers.map((s) => (
              <li key={s.name}>
                <button role="option" aria-selected={s.name === st.server} className={s.name === st.server ? "on" : undefined}
                  disabled={busy} onClick={() => s.name !== st.server && pick(s.name)} title={s.error || s.url}>
                  <span className={"dot " + (s.ollama ? "ok" : "bad")} />
                  <span className="mono">
                    {s.name}
                    <span className="server-url">{s.url}</span>
                  </span>
                  {s.name === st.default_server && <span className="tag">default</span>}
                  {s.name === st.server && <span className="tag now">in use</span>}
                  {!s.ollama && <span className="tag">down</span>}
                </button>
              </li>
            ))}
          </ul>
          {st.server_source === "ui" && st.default_server && (
            <div className="popover-actions">
              <button className="btn small" disabled={busy} onClick={() => pick("")} title="Use the server from the config / OLLAMA_SERVER again">
                Use default ({st.default_server})
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

/** The model every new scan and fix uses; click to pick another one. */
export function ModelPicker() {
  const { status: st, setModel } = useApp();
  const [open, setOpen] = useState(false);
  const [choice, setChoice] = useState("");
  const [busy, setBusy] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const current = st?.model ?? "";
  useEffect(() => {
    if (open) setChoice(current);   // only when it opens: a status refresh must not wipe what you typed
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  useDismiss(open, setOpen, box);
  if (!st) return null;

  const installed = st.models || [];
  const name = choice.trim();
  const known = installed.includes(name);
  const valid = /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$/.test(name);
  const save = async (value: string) => {
    setBusy(true);
    const ok = await setModel(value);
    setBusy(false);
    if (ok) setOpen(false);
  };
  const dot = !st.ollama ? "bad" : st.model_available ? "ok" : "warn";
  return (
    <div className="model-picker" ref={box}>
      <button className="pill keep pill-button" aria-expanded={open} aria-haspopup="dialog" onClick={() => setOpen(!open)}
        title={!st.ollama ? "Ollama is not reachable" : st.model_available ? "Model in use; click to change" : `Not in Ollama yet: ollama pull ${st.model}`}>
        <span className={"dot " + dot} />
        {st.model}
        <span className="caret">▾</span>
      </button>
      {open && (
        <div className="popover" role="dialog" aria-label="Model">
          <h3>Model</h3>
          <p className="muted small">Used for every new scan and fix. A model set in a repo's Options still wins there.</p>
          {installed.length > 0 ? (
            <ul className="model-list" role="listbox" aria-label="Models in Ollama">
              {installed.map((m) => (
                <li key={m}>
                  <button role="option" aria-selected={m === name} className={m === name ? "on" : undefined} onClick={() => setChoice(m)}>
                    <span className="mono">{m}</span>
                    {m === st.default_model && <span className="tag">default</span>}
                    {m === st.model && <span className="tag now">in use</span>}
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="muted small">{st.ollama ? "Ollama has no models yet." : "Ollama is not reachable, so its models are not listed."}</p>
          )}
          <label className="field">
            <span className="small muted">Or type a name</span>
            <input className="mono" value={choice} onChange={(e) => setChoice(e.target.value)} placeholder="qwen3-coder:30b" spellCheck={false} />
          </label>
          {name && valid && !known && st.ollama && (
            <p className="hint-warn small">Not in Ollama yet. On the Ollama machine run <code>ollama pull {name}</code>, or scans will fail.</p>
          )}
          {name && !valid && <p className="hint-warn small">Not a valid model name.</p>}
          <div className="popover-actions">
            {st.model_source === "ui" && (
              <button className="btn small" disabled={busy} onClick={() => save("")} title="Use the model from the config / HELMREVIEW_MODEL again">
                Use default ({st.default_model})
              </button>
            )}
            <button className="btn small primary" disabled={busy || !valid || name === st.model} onClick={() => save(name)}>
              {busy ? "Saving…" : "Use this model"}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

export function Login() {
  const { setAuthed, refreshRepos } = useApp();
  const [token, setToken] = useState("");
  const [error, setError] = useState("");
  const [ssoUrl, setSsoUrl] = useState<string | null>(null);
  // null until the server has said whether single sign-on is on: with SSO the token form is not shown
  const [sso, setSso] = useState<boolean | null>(null);
  useEffect(() => {
    // Public endpoint: whether SSO is on and its login link.
    fetch("/api/login-info", { credentials: "same-origin" })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        setSsoUrl(d && typeof d.sso_url === "string" ? d.sso_url : null);
        setSso(!!(d && d.sso));
      })
      .catch(() => { setSsoUrl(null); setSso(false); });
  }, []);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError("");
    try {
      await api("login", { method: "POST", body: { token } });
      setToken("");
      setAuthed(true);
      refreshRepos();
    } catch (err) {
      setError(err instanceof AuthError ? "Wrong token." : (err as Error).message);
    }
  };
  return (
    <div className="center-box">
      <img src="/favicon.svg" alt="" width={44} height={44} />
      <h1>{sso ? "Sign in" : "Access token needed"}</h1>
      {sso === false && (
        <>
        <p>Open the link that <code>helmreview serve</code> printed in the terminal, or paste the token here.</p>
        <form onSubmit={submit}>
          <input type="password" placeholder="token" autoComplete="off" required autoFocus value={token} onChange={(e) => setToken(e.target.value)} />
          <button className="btn primary" type="submit">Sign in</button>
        </form>
        </>
      )}
      {ssoUrl && (
        <p className="sso-login">
          <a className="btn" href={ssoUrl}>Sign in with SSO (authentik)</a>
        </p>
      )}
      <div className="form-error">{error}</div>
    </div>
  );
}

export function Toasts() {
  const { toasts, dismiss } = useApp();
  if (!toasts.length) return null;
  return (
    <div className="toasts" role="status" aria-live="polite">
      {toasts.map((t) => (
        <div key={t.id} className={"toast" + (t.kind ? " " + t.kind : "")}>
          <span>{t.text}</span>
          {t.link && (t.link.href ? (
            <a href={t.link.href} download={t.link.download || undefined} onClick={() => dismiss(t.id)}>{t.link.label}</a>
          ) : (
            <button className="linklike" onClick={() => { t.link!.onClick?.(); dismiss(t.id); }}>{t.link.label}</button>
          ))}
          <button className="toast-x" onClick={() => dismiss(t.id)} aria-label="Dismiss">✕</button>
        </div>
      ))}
    </div>
  );
}
