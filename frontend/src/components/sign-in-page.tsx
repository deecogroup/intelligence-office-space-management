/**
 * The sign-in page, as the Login boards of ui-ux-template.html and ui-guide.md (Sign in):
 * one card, a Microsoft and a Google button (44px, same width, 4px corners), and a banner
 * for why staff are here. Logos are never redrawn: Microsoft's is the official symbol file;
 * Google's official mark goes in the dashed square once the brand file is added.
 */

/** Why the page shows: the API's `sign_in_error` codes, plus the app's own two. */
export type SignInNotice =
  | "session_ended"
  | "unreachable"
  | "not_allowed"
  | "email_unverified"
  | "no_email"
  | "state_mismatch"
  | "invalid_token"
  | "provider_error"
  | "provider_unavailable";

const NOTICES: Record<SignInNotice, { tone: "info" | "error"; title: string; text: string }> = {
  session_ended: {
    tone: "info",
    title: "You were signed out.",
    text: "Your session ended. Sign in again and you will return to the page you were on.",
  },
  unreachable: {
    tone: "error",
    title: "BeBee Operations cannot be reached.",
    text: "Check your connection and reload the page. If it keeps happening, tell your BeBee administrator.",
  },
  not_allowed: {
    tone: "error",
    title: "This account cannot use BeBee Operations.",
    text: "The account you signed in with is not on the staff list. Ask your BeBee administrator to add your email, or sign in with a different account.",
  },
  email_unverified: {
    tone: "error",
    title: "This account cannot use BeBee Operations.",
    text: "Its email address is not verified. Sign in with an account whose email is verified.",
  },
  no_email: {
    tone: "error",
    title: "This account cannot use BeBee Operations.",
    text: "It did not give an email address. Sign in with a different account.",
  },
  state_mismatch: {
    tone: "error",
    title: "Sign-in did not finish.",
    text: "It took too long or was started in another tab. Please try again.",
  },
  invalid_token: {
    tone: "error",
    title: "Sign-in did not finish.",
    text: "The answer from the sign-in service could not be checked. Please try again.",
  },
  provider_error: {
    tone: "error",
    title: "Sign-in did not finish.",
    text: "The sign-in service stopped it. Please try again.",
  },
  provider_unavailable: {
    tone: "error",
    title: "This sign-in is not available yet.",
    text: "Try the other button, or ask your BeBee administrator.",
  },
};

export function SignInPage({ notice }: { notice: SignInNotice | null }) {
  const shown = notice ? (NOTICES[notice] ?? NOTICES.provider_error) : null;
  return (
    <div className="signin">
      <div className="signin-brand">
        <span>BeBee</span>
        <span>Operations</span>
      </div>
      <main className="signin-card">
        <h1>Sign in</h1>
        {shown ? (
          <div
            role={shown.tone === "error" ? "alert" : "status"}
            className={`signin-banner signin-banner-${shown.tone}`}
          >
            <strong>{shown.title}</strong> {shown.text}
          </div>
        ) : (
          <p className="signin-lead">
            Use your Microsoft work or school account, or your Google account. Only staff on BeBee&apos;s
            allowed list can sign in.
          </p>
        )}
        <div className="signin-buttons">
          <a className="signin-ms" href="/api/v1/auth/login/entra">
            {/* The official Microsoft symbol, unchanged. */}
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src="/brand/microsoft-logo.png" alt="" width={21} height={21} />
            Sign in with Microsoft
          </a>
          <a className="signin-google" href="/api/v1/auth/login/google">
            <span aria-hidden className="signin-google-mark" />
            Sign in with Google
          </a>
        </div>
        <p className="signin-foot">
          There is no password here. Your Microsoft or Google account signs you in, with its own two-step
          verification.
        </p>
      </main>
      <p className="signin-help">Cannot sign in? Ask your BeBee administrator to add your email.</p>
    </div>
  );
}
