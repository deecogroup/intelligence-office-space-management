"use client";

import { useEffect, useRef, useState } from "react";
import { apiRequest } from "@/lib/api";

type StaffUser = { id: string; email: string; full_name: string };

function initials(name: string) {
  const words = name.trim().split(/\s+/).filter(Boolean);
  const letters = words.length > 1 ? [words[0], words[words.length - 1]] : words;
  return letters.map((w) => w[0]!.toUpperCase()).join("");
}

/**
 * The account menu, top right of the header (UI/UX template): initials and name; opening it
 * shows the name and email. Role, the sign-in provider and Sign out join it with staff sign-in
 * (#19 task 5); the API does not return them yet.
 */
export function AppUser() {
  const [user, setUser] = useState<StaffUser | null>(null);
  const menu = useRef<HTMLDetailsElement>(null);

  useEffect(() => {
    apiRequest<StaffUser>("/v1/platform/me")
      .then(setUser)
      .catch(() => setUser(null));
  }, []);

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

  if (!user) return null;
  const name = user.full_name || user.email;
  return (
    <details ref={menu} className="app-user">
      <summary aria-label={`Account menu for ${name}`}>
        <span aria-hidden className="app-user-initials">
          {initials(name)}
        </span>
        {name}
        <span aria-hidden className="app-user-caret">
          ▾
        </span>
      </summary>
      <div className="app-user-menu">
        <div className="app-user-name">{name}</div>
        {user.full_name && <div className="app-user-email">{user.email}</div>}
      </div>
    </details>
  );
}
