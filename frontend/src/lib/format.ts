// Indian-style rupee formatting (₹1,23,456.78) and friendly dates.
const inrFmt = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR",
  minimumFractionDigits: 2, maximumFractionDigits: 2 });
const inrShort = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR",
  maximumFractionDigits: 0 });

/** Rupees (number) → "₹1,23,456.78". */
export const rupees = (v: number | null | undefined) => (v == null ? "—" : inrFmt.format(v));
export const rupeesShort = (v: number) => inrShort.format(v);

export function day(iso: string | null | undefined) {
  if (!iso) return "—";
  const d = new Date(iso.length === 10 ? iso + "T00:00:00" : iso);
  return d.toLocaleDateString("en-GB", { day: "2-digit", month: "short", year: "numeric" });
}

export function monthLabel(ym: string) {
  return new Date(ym + "-01T00:00:00").toLocaleDateString("en-GB", { month: "short", year: "numeric" });
}

export function period(a: string | null, b: string | null) {
  if (!a && !b) return "—";
  return `${day(a)} – ${day(b)}`;
}

export const pct = (v: number | null | undefined) =>
  v == null ? "—" : `${Math.round(v * 1000) / 10}%`;

export const titleCase = (s: string | null | undefined) =>
  (s ?? "").toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase());

export const anomalyLabel: Record<string, string> = {
  duplicate_charge: "Duplicate charge",
  large_debit: "Unusually large",
  new_recurring: "New recurring payment",
  fee_spike: "Fee spike",
};
