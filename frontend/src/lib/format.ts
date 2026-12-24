/** Rupees the way a statement prints them: "₹557", "₹16.50" (never "₹16.5"). For a signed figure: SignedRupees. */
export function rupees(value: number): string {
  const rounded = Math.round(value * 100) / 100
  const digits = Number.isInteger(rounded) ? 0 : 2
  return `₹${rounded.toLocaleString('en-IN', { minimumFractionDigits: digits, maximumFractionDigits: digits })}`
}
