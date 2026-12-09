/** "up to 3" for the simple setup's ceiling ([1, max]), "8.5–11.5" for an advanced target window. */
export const oddsRange = ([low, high]: [number, number]) => (low <= 1 ? `up to ${high}` : `${low}–${high}`)
