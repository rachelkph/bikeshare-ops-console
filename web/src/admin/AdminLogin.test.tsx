import { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { HttpError } from "../api";
import AdminLogin from "./AdminLogin";

function Harness({ onSignIn }: { onSignIn: (password: string) => Promise<void> }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button onClick={() => setOpen(true)}>Admin</button>
      {open ? <AdminLogin onClose={() => setOpen(false)} onSignIn={onSignIn} /> : null}
    </>
  );
}

test("opens as a labelled, modal dialog focused on the password field", () => {
  render(<Harness onSignIn={vi.fn()} />);
  const adminButton = screen.getByRole("button", { name: "Admin" });
  adminButton.focus();
  fireEvent.click(adminButton);

  const dialog = screen.getByRole("dialog", { name: "Admin sign-in" });
  expect(dialog).toHaveAttribute("aria-modal", "true");
  expect(screen.getByLabelText("Password")).toHaveFocus();
});

test("Escape closes the dialog and returns focus to the Admin button", () => {
  render(<Harness onSignIn={vi.fn()} />);
  const adminButton = screen.getByRole("button", { name: "Admin" });
  adminButton.focus();
  fireEvent.click(adminButton);
  expect(screen.getByRole("dialog")).toBeInTheDocument();

  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(adminButton).toHaveFocus();
});

test("Cancel closes the dialog without signing in", () => {
  const onClose = vi.fn();
  const onSignIn = vi.fn();
  render(<AdminLogin onClose={onClose} onSignIn={onSignIn} />);
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(onClose).toHaveBeenCalled();
  expect(onSignIn).not.toHaveBeenCalled();
});

test("a wrong password shows the 401 error", async () => {
  const onSignIn = vi.fn().mockRejectedValue(new HttpError(401, "Wrong password"));
  render(<AdminLogin onClose={vi.fn()} onSignIn={onSignIn} />);
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "nope" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
  expect(await screen.findByText("Wrong password")).toBeInTheDocument();
});

test("rate limiting (429) shows the slow-down message", async () => {
  const onSignIn = vi.fn().mockRejectedValue(new HttpError(429, "Too many requests — slow down"));
  render(<AdminLogin onClose={vi.fn()} onSignIn={onSignIn} />);
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "secret" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
  expect(await screen.findByText("Too many attempts — try again in a minute")).toBeInTheDocument();
});

test("no admin password configured (503) shows a setup message", async () => {
  const onSignIn = vi.fn().mockRejectedValue(new HttpError(503, "Admin login is not configured"));
  render(<AdminLogin onClose={vi.fn()} onSignIn={onSignIn} />);
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "secret" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
  expect(await screen.findByText("Admin login isn't set up on this server")).toBeInTheDocument();
});

test("a network failure shows a short generic message", async () => {
  const onSignIn = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
  render(<AdminLogin onClose={vi.fn()} onSignIn={onSignIn} />);
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "secret" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
  expect(await screen.findByText("Couldn't sign in — try again.")).toBeInTheDocument();
});

test("a successful sign-in closes the dialog", async () => {
  const onClose = vi.fn();
  const onSignIn = vi.fn().mockResolvedValue(undefined);
  render(<AdminLogin onClose={onClose} onSignIn={onSignIn} />);
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "secret" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
  await waitFor(() => expect(onClose).toHaveBeenCalled());
  expect(onSignIn).toHaveBeenCalledWith("secret");
});
