"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { type ReactNode, createContext, useCallback, useContext, useEffect, useState } from "react";
import { ApiError, SIGNED_OUT_EVENT, apiRequest } from "@/lib/api";
import { type SignInNotice, SignInPage } from "./sign-in-page";

/**
 * Staff sign-in for the whole staff app (#30, on the backend of #19 task 5). The app asks the
 * API who is signed in; with no session it shows the sign-in page instead of the app:
 * - `/?sign_in_error=<code>`: the provider sign-in failed (the API's fixed reason codes).
 * - A 401 after this tab was signed in: "You were signed out", and after signing in again
 *   the app returns to the page staff were on (kept in this tab's storage).
 * The provider buttons are plain links to `/api/v1/auth/login/{provider}`; the API sets the
 * session cookie and sends the browser back to `/`.
 */

export type StaffUser = { id: string; email: string; full_name: string; role?: string };

type AuthValue = { user: StaffUser; signOut: () => Promise<void> };
const AuthContext = createContext<AuthValue | null>(null);

/** The signed-in staff member; only inside the signed-in app. */
export function useStaffUser(): AuthValue | null {
  return useContext(AuthContext);
}

const WAS_SIGNED_IN = "deeco-signed-in";
const RETURN_TO = "deeco-return-to";

function storage(action: (s: Storage) => void) {
  try {
    action(sessionStorage);
  } catch {
    // No storage (private window): no return to the page, the rest works.
  }
}

type State =
  | { kind: "loading" }
  | { kind: "signed-in"; user: StaffUser }
  | { kind: "signed-out"; notice: SignInNotice | null }
  | { kind: "unreachable" };

/**
 * The sign-in page is off until staff sign-in is live (#19 task 5, PR #81): build with
 * `NEXT_PUBLIC_SIGN_IN_PAGE=on` to turn it on. While it is off the app always shows, and the
 * account menu appears only when the API knows the user (the dev user locally).
 */
const SIGN_IN_PAGE = process.env.NEXT_PUBLIC_SIGN_IN_PAGE === "on";

export function AuthGate({ children }: { children: ReactNode }) {
  return SIGN_IN_PAGE ? <SignInGate>{children}</SignInGate> : <OpenGate>{children}</OpenGate>;
}

/** Sign-in page off: no gate; the user, when there is one, fills the account menu. */
function OpenGate({ children }: { children: ReactNode }) {
  const router = useRouter();
  const [user, setUser] = useState<StaffUser | null>(null);

  useEffect(() => {
    apiRequest<StaffUser>("/v1/platform/me")
      .then(setUser)
      .catch(() => setUser(null));
  }, []);

  const signOut = useCallback(async () => {
    await apiRequest<void>("/v1/auth/logout", { method: "POST" });
    setUser(null);
    router.replace("/");
  }, [router]);

  return (
    <AuthContext.Provider value={user ? { user, signOut } : null}>{children}</AuthContext.Provider>
  );
}

function SignInGate({ children }: { children: ReactNode }) {
  const params = useSearchParams();
  const pathname = usePathname();
  const router = useRouter();
  const [state, setState] = useState<State>({ kind: "loading" });

  const signedOut = useCallback((notice: SignInNotice | null) => {
    storage((s) => {
      // Back to this page after signing in (a link from a staff email, or a session that
      // ended); `/` is where a failed sign-in lands, so it keeps the page saved before.
      if (window.location.pathname !== "/") {
        s.setItem(RETURN_TO, window.location.pathname + window.location.search);
      }
      s.removeItem(WAS_SIGNED_IN);
    });
    setState({ kind: "signed-out", notice });
  }, []);

  const error = params.get("sign_in_error");

  useEffect(() => {
    let wasSignedIn = false;
    storage((s) => (wasSignedIn = s.getItem(WAS_SIGNED_IN) === "1"));
    apiRequest<StaffUser>("/v1/platform/me")
      .then((user) => {
        storage((s) => s.setItem(WAS_SIGNED_IN, "1"));
        setState({ kind: "signed-in", user });
      })
      .catch((e) => {
        if (!(e instanceof ApiError && e.status === 401)) setState({ kind: "unreachable" });
        else if (error) signedOut(error as SignInNotice);
        else signedOut(wasSignedIn ? "session_ended" : null);
      });
  }, [error, signedOut]);

  // Any later 401 means the session ended (expired, or the staff member was deactivated).
  useEffect(() => {
    if (state.kind !== "signed-in") return;
    const onSignedOut = () => signedOut("session_ended");
    window.addEventListener(SIGNED_OUT_EVENT, onSignedOut);
    return () => window.removeEventListener(SIGNED_OUT_EVENT, onSignedOut);
  }, [state.kind, signedOut]);

  // Just signed in (the API sends the browser to `/`): back to the page from before.
  useEffect(() => {
    if (state.kind !== "signed-in" || pathname !== "/") return;
    let target: string | null = null;
    storage((s) => {
      target = s.getItem(RETURN_TO);
      s.removeItem(RETURN_TO);
    });
    if (target && target !== "/") router.replace(target);
  }, [state.kind, pathname, router]);

  const signOut = useCallback(async () => {
    await apiRequest<void>("/v1/auth/logout", { method: "POST" });
    signedOut(null);
    // Signing out on purpose: the next sign-in starts at the main page.
    storage((s) => s.removeItem(RETURN_TO));
    router.replace("/");
  }, [signedOut, router]);

  if (state.kind === "loading") return <div className="auth-loading" role="status" aria-label="Loading" />;
  if (state.kind === "unreachable") return <SignInPage notice="unreachable" />;
  if (state.kind === "signed-out") return <SignInPage notice={state.notice} />;
  return <AuthContext.Provider value={{ user: state.user, signOut }}>{children}</AuthContext.Provider>;
}
