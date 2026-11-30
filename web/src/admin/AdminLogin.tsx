// The admin sign-in dialog: a password field over a backdrop. Escape closes
// it, Tab stays trapped inside it, and focus returns to whatever opened it
// (the footer's Admin button) once it's gone.

import { useEffect, useId, useRef, useState } from "react";
import { HttpError } from "../api";

function loginErrorMessage(err: unknown): string {
  if (err instanceof HttpError) {
    if (err.status === 401) return "Wrong password";
    if (err.status === 429) return "Too many attempts — try again in a minute";
    if (err.status === 503) return "Admin login isn't set up on this server";
  }
  return "Couldn't sign in — try again.";
}

const FOCUSABLE = 'button, input, [href], [tabindex]:not([tabindex="-1"])';

interface Props {
  onClose: () => void;
  onSignIn: (password: string) => Promise<void>;
}

export default function AdminLogin({ onClose, onSignIn }: Props) {
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const passwordInputRef = useRef<HTMLInputElement>(null);
  const titleId = useId();

  // Remember what had focus (the Admin button) so it gets it back on close.
  useEffect(() => {
    const previouslyFocused = document.activeElement as HTMLElement | null;
    passwordInputRef.current?.focus();
    return () => {
      previouslyFocused?.focus();
    };
  }, []);

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
        return;
      }
      if (e.key !== "Tab") return;
      const focusable = dialogRef.current?.querySelectorAll<HTMLElement>(FOCUSABLE);
      if (!focusable || focusable.length === 0) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    }
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  async function submit() {
    setSubmitting(true);
    setError(null);
    try {
      await onSignIn(password);
      onClose();
    } catch (err) {
      setError(loginErrorMessage(err));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="modal-backdrop">
      <div
        ref={dialogRef}
        className="panel modal-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        <h2 id={titleId} className="panel-title">
          Admin sign-in
        </h2>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void submit();
          }}
        >
          <label htmlFor="admin-password" className="visually-hidden">
            Password
          </label>
          <input
            id="admin-password"
            ref={passwordInputRef}
            type="password"
            className="modal-input"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
          />
          {error !== null ? (
            <p className="ack-error" role="status">
              {error}
            </p>
          ) : null}
          <div className="modal-actions">
            <button type="button" className="btn btn--ghost" onClick={onClose}>
              Cancel
            </button>
            <button type="submit" className="btn btn--primary" disabled={submitting || password === ""}>
              Sign in
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
