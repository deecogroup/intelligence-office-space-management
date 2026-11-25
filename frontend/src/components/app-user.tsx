"use client";

import { useEffect, useState } from "react";
import { apiRequest } from "@/lib/api";

type StaffUser = { id: string; email: string; full_name: string };

function initials(name: string) {
  const words = name.trim().split(/\s+/).filter(Boolean);
  const letters = words.length > 1 ? [words[0], words[words.length - 1]] : words;
  return letters.map((w) => w[0]!.toUpperCase()).join("");
}

/** The signed-in staff user, top right of the header, as in the mock. */
export function AppUser() {
  const [user, setUser] = useState<StaffUser | null>(null);

  useEffect(() => {
    apiRequest<StaffUser>("/v1/platform/me")
      .then(setUser)
      .catch(() => setUser(null));
  }, []);

  if (!user) return null;
  return (
    <div className="app-user">
      <span aria-hidden className="app-user-initials">
        {initials(user.full_name || user.email)}
      </span>
      <span>{user.full_name || user.email}</span>
    </div>
  );
}
