export function formatPrice(value: number | null | undefined, currency: string): string {
  if (value == null) return "n/a";
  return new Intl.NumberFormat(currency === "INR" ? "en-IN" : "en-US", {
    style: "currency",
    currency,
    maximumFractionDigits: 2,
  }).format(value);
}

export function formatNumber(value: number | null | undefined): string {
  if (value == null) return "n/a";
  return new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 }).format(value);
}

export function formatDateTimeUtc(iso: string | null | undefined): string {
  if (!iso) return "n/a";
  const d = new Date(iso);
  return `${d.toISOString().slice(0, 16).replace("T", " ")} UTC`;
}

export function formatSession(iso: string | null | undefined): string {
  if (!iso) return "n/a";
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(Date.UTC(y!, m! - 1, d!)).toLocaleDateString("en-GB", {
    day: "numeric", month: "short", year: "numeric", timeZone: "UTC",
  });
}

/** Subtract whole months from a YYYY-MM-DD string without timezone drift. */
export function monthsBefore(iso: string, months: number): string {
  const [y, m, d] = iso.split("-").map(Number);
  const dt = new Date(Date.UTC(y!, m! - 1 - months, d!));
  return dt.toISOString().slice(0, 10);
}

export function pctChange(from: number | null | undefined, to: number | null | undefined): number | null {
  if (from == null || to == null || from === 0) return null;
  return (to / from - 1) * 100;
}

/** Whole amounts, e.g. "\u20b910,000" or "$10,000". */
export function formatMoney(value: number, currency: string): string {
  return new Intl.NumberFormat(currency === "INR" ? "en-IN" : "en-US", {
    style: "currency", currency, maximumFractionDigits: 0,
  }).format(value);
}

export function signedPct(value: number, digits = 1): string {
  const s = Math.abs(value).toFixed(digits);
  return `${Number(s) === 0 ? "" : value > 0 ? "+" : "\u2212"}${s}%`;
}

/** Calendar days between a YYYY-MM-DD date and today. */
export function daysSince(iso: string | null): number | null {
  return iso ? Math.floor((Date.now() - Date.parse(`${iso}T00:00:00Z`)) / 86_400_000) : null;
}

/** Large amounts in the units people use: crore and lakh for rupees, M and B for dollars. */
export function formatTurnover(value: number, currency: string): string {
  if (currency === "INR") {
    return value >= 1e7 ? `\u20b9${(value / 1e7).toLocaleString("en-IN", { maximumFractionDigits: value >= 1e8 ? 0 : 1 })} crore`
      : `\u20b9${(value / 1e5).toLocaleString("en-IN", { maximumFractionDigits: 1 })} lakh`;
  }
  return new Intl.NumberFormat("en-US", { style: "currency", currency, notation: "compact", maximumFractionDigits: 1 }).format(value);
}
