// SPDX-License-Identifier: Apache-2.0
// The order entity types are listed in. Their colours are the CSS tokens --c-<type> (class t-<type>).

export const ENTITY_TYPES = ["work", "dataset", "method", "idea", "claim", "observation", "topic", "concept", "organism", "modality"] as const;

/** The display face for measuring labels on a canvas (the first family of the token, unquoted). */
export function graphFont(): string {
  const families = getComputedStyle(document.documentElement).getPropertyValue("--font-display");
  return families.split(",")[0].replace(/"/g, "").trim() || "sans-serif";
}
