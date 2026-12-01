"use client";

import { App } from "antd";
import { useEffect, useRef, useState } from "react";
import { useStaffUser } from "./auth";

function initials(name: string) {
  const words = name.trim().split(/\s+/).filter(Boolean);
  const letters = words.length > 1 ? [words[0], words[words.length - 1]] : words;
  return letters.map((w) => w[0]!.toUpperCase()).join("");
}

const roleName = (role: string) => role.charAt(0).toUpperCase() + role.slice(1).replace(/_/g, " ");

/**
 * The account menu, top right of the header (UI/UX template): initials, name and role;
 * opening it shows the email, the role and Sign out. "Signed in with" joins it when the API
 * says which provider was used.
 */
export function AppUser() {
  const auth = useStaffUser();
  const { message } = App.useApp();
  const menu = useRef<HTMLDetailsElement>(null);
  const [signingOut, setSigningOut] = useState(false);

  // A click elsewhere or Escape closes the menu, as for any menu.
  useEffect(() => {
    const close = (e: MouseEvent | KeyboardEvent) => {
      const el = menu.current;
      if (!el?.open) return;
      if (e instanceof KeyboardEvent) {
        if (e.key !== "Escape") return;
        el.open = false;
        el.querySelector("summary")?.focus();
      } else if (!el.contains(e.target as Node)) {
        el.open = false;
      }
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", close);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", close);
    };
  }, []);

  if (!auth) return null;
  const { user, signOut } = auth;
  const name = user.full_name || user.email;
  const role = user.role ? roleName(user.role) : null;
  return (
    <details ref={menu} className="app-user">
      <summary aria-label={`Account menu for ${name}`}>
        <span aria-hidden className="app-user-initials">
          {initials(name)}
        </span>
        {role ? `${name} · ${role}` : name}
        <span aria-hidden className="app-user-caret">
          ▾
        </span>
      </summary>
      <div className="app-user-menu" role="menu">
        <div className="app-user-who">
          <div className="app-user-name">{name}</div>
          {user.full_name && <div className="app-user-email">{user.email}</div>}
          {role && <span className="app-user-role">Role: {role}</span>}
        </div>
        <button
          type="button"
          role="menuitem"
          className="app-user-signout"
          disabled={signingOut}
          onClick={async () => {
            setSigningOut(true);
            try {
              await signOut();
            } catch {
              message.error("Could not sign out. Please try again.");
              setSigningOut(false);
            }
          }}
        >
          {signingOut ? "Signing out…" : "Sign out"}
        </button>
      </div>
    </details>
  );
}
