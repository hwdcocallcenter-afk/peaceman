// Login page text and message rules (approved design "Page 1: Login"). Pure data and functions so they can be tested without a browser.
// Nothing here talks to the server. Messages never reveal whether a username exists.
import type { Lang } from "./lang";

export interface LoginText {
  subtitle: string; username: string; password: string; show: string; hide: string; forgot: string; signIn: string; signingIn: string;
  notice: string; mfaStep: string; mfaLabel: string; verify: string; back: string;
  failed: string; wrongCode: string; throttled: string; unreachable: string; sessionEnded: string;
  forgotTitle: string; forgotBody: string; forgotCopy: string; forgotCopied: string; forgotClose: string; forgotMessage: (user: string) => string;
}

export const LOGIN_TEXT: Record<Lang, LoginText> = {
  en: {
    subtitle: "Sign in to the security console", username: "Username", password: "Password", show: "Show", hide: "Hide", forgot: "Forgot password?", signIn: "Sign in", signingIn: "Signing in...",
    notice: "Authorized use only. Sign-ins and actions are recorded.", mfaStep: "Step 2 of 2: enter the 6-digit code from your authenticator app.", mfaLabel: "Authenticator code", verify: "Verify", back: "Back",
    failed: "Sign-in failed. Check your username and password.", wrongCode: "That code is not valid. Check the time on your phone and try again.",
    throttled: "Too many attempts. Try again later or contact your administrator.", unreachable: "Cannot reach the server. Check your network and try again.",
    sessionEnded: "Your session ended. Sign in again to continue.",
    forgotTitle: "Forgot password", forgotBody: "Password reset is handled by your administrator. Send them your username and ask for a reset.",
    forgotCopy: "Copy request message", forgotCopied: "Copied. Send it to your administrator.", forgotClose: "Close",
    forgotMessage: (user) => (user ? `Please reset the SmartCamira password for the user "${user}".` : "Please reset my SmartCamira password."),
  },
  so: {
    subtitle: "Gal xarunta amniga", username: "Magaca isticmaalaha", password: "Erayga sirta ah", show: "Muuji", hide: "Qari", forgot: "Ma illowday erayga sirta ah?", signIn: "Gal", signingIn: "Waa la galayaa...",
    notice: "Waxaa loogu talagalay isticmaale la oggolaaday kaliya. Galitaannada iyo ficillada waa la diiwaangeliyaa.", mfaStep: "Tallaabada 2 ee 2: geli koodka 6-god ee app-ka xaqiijinta.", mfaLabel: "Koodka xaqiijinta", verify: "Xaqiiji", back: "Dib",
    failed: "Galitaanku wuu fashilmay. Hubi magaca iyo erayga sirta ah.", wrongCode: "Koodkaas ma ahan mid sax ah. Hubi saacadda taleefankaaga oo isku day mar kale.",
    throttled: "Isku day aad u badan. Mar dambe isku day ama la xiriir maamulaha.", unreachable: "Serverka lama gaari karo. Hubi shabakadda oo isku day mar kale.",
    sessionEnded: "Fadhigaagii wuu dhammaaday. Mar kale gal si aad u sii wadato.",
    forgotTitle: "Ma illowday erayga sirta ah", forgotBody: "Beddelaadda erayga sirta ah waxaa sameeya maamulahaaga. U sii magacaaga isticmaalaha oo weydiiso inuu dib u dejiyo.",
    forgotCopy: "Nuqul ka qaad fariinta codsiga", forgotCopied: "La nuqulay. U dir maamulahaaga.", forgotClose: "Xir",
    forgotMessage: (user) => (user ? `Fadlan dib u deji erayga sirta ah ee SmartCamira ee isticmaalaha "${user}".` : "Fadlan dib u deji erayga sirta ah ee SmartCamira."),
  },
};

/** Which message to show for a failed request. `status` is the HTTP status, or 0 when the request never got an answer (network error). */
export function loginErrorKey(status: number, step: "password" | "mfa"): "failed" | "wrongCode" | "throttled" | "unreachable" | "server" {
  if (status === 0) return "unreachable";
  if (status === 429) return "throttled";
  if (status === 401 || status === 400 || status === 403) return step === "mfa" ? "wrongCode" : "failed";
  return "server";  // anything else (for example 500): the server's own sentence is shown
}

let sessionEnded = false;
/** Called when a signed-in session is rejected by the server (401), so the next Login screen can say why. */
export const markSessionEnded = (): void => { sessionEnded = true; };
/** Returns true once, then forgets, so the notice does not return after the next sign-in. */
export function takeSessionEnded(): boolean { const v = sessionEnded; sessionEnded = false; return v; }

/** The six-digit code field accepts digits only, at most six. */
export const cleanCode = (v: string): string => v.replace(/\D/g, "").slice(0, 6);
