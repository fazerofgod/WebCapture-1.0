/* Utilitaires partagés : statuts, URL sûres, formats. */

const OK = ["#067647", "#ECFDF3"], WARN = ["#B54708", "#FFFAEB"];
const BAD = ["#B42318", "#FEF3F2"], INFO = ["#175CD3", "#EFF8FF"];
const NEUTRAL = ["#414651", "#F5F5F5"];
export const STATUS = {
  success: ["Analysée", ...OK],
  error: ["Erreur", ...BAD],
  capture_error: ["Capture dégradée", ...WARN],
  degraded: ["Capture dégradée", ...WARN],
  blocked: ["Bloquée", ...NEUTRAL],
  external: ["Redirection externe", ...NEUTRAL],
  resource: ["Ressource non HTML", ...INFO],
  pending: ["En attente", ...NEUTRAL],
  duplicate: ["Doublon (redirection)", ...NEUTRAL],
  not_analyzed: ["Non analysée", ...NEUTRAL]
};
export const statusInfo = s => STATUS[s] || [s, ...NEUTRAL];
export const PROBLEMS = new Set(["error", "capture_error", "degraded", "blocked"]);
export const VIA = { start: "Page de départ", links: "Liens", sitemap: "Sitemap" };

export function safeHref(value) {
  try {
    const u = new URL(String(value));
    return u.protocol === "http:" || u.protocol === "https:" ? u.href : null;
  } catch (_) { return null; }
}

/* URL dont une partie a été masquée (secrets) : jamais cliquable */
export function isMasked(value) {
  const t = String(value);
  let d = t;
  try { d = decodeURIComponent(t); } catch (_) { /* garde le brut */ }
  return /\[MASQU(É|E|%C3%89)\]/i.test(t) || /\[MASQU(É|E)\]/i.test(d);
}

/* nom de classeur sûr : un simple nom de fichier .xlsx du pack */
export function safeExcel(name) {
  return typeof name === "string" && /^[\w.\- ]{1,120}\.xlsx$/i.test(name)
    && !name.includes("..") ? name : null;
}

export function fmt(n) {
  return String(Math.round(n)).replace(/\B(?=(\d{3})+(?!\d))/g, " ");
}

/* localStorage protégé (file://, navigation privée, stockage refusé) */
export function storeGet(key) {
  try { return window.localStorage.getItem(key); } catch (_) { return null; }
}
export function storeSet(key, value) {
  try { window.localStorage.setItem(key, value); } catch (_) { /* ignoré */ }
}
