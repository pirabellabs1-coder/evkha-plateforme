/** Petites fonctions de l'écran de la lettre, hors des composants. */

import type { TagRef } from "../../api";

/** La clé de cache des tags de l'audience, partagée par la lettre et l'audience. */
export const CLE_TAGS = ["admin", "audience", "tags"] as const;

/** « formation, LegalPlace » ou « Toute la liste ». */
export function nomsDesTags(tags: TagRef[]): string {
  return tags.length === 0 ? "Toute la liste" : tags.map((t) => t.nom).join(", ");
}

/** Une adresse de lien acceptable : web ou courriel. Le serveur refuse le
 *  reste de toute façon ; on le dit ici, au moment de la saisie. */
export function adresseDeLien(saisie: string): string | null {
  const brute = saisie.trim();
  if (!brute) return null;
  if (/^mailto:[^\s@]+@[^\s@]+$/i.test(brute)) return brute;
  if (/^[^\s@:/]+@[^\s@]+\.[^\s@]+$/.test(brute)) return `mailto:${brute}`;
  const avecSchema = /^https?:\/\//i.test(brute) ? brute : `https://${brute}`;
  try {
    const url = new URL(avecSchema);
    return url.hostname.includes(".") ? url.toString() : null;
  } catch {
    return null;
  }
}

/** Le message d'un refus du serveur, ou `repli` s'il n'en a pas donné. */
export function message(cause: unknown, repli: string): string {
  return cause instanceof Error && cause.message ? cause.message : repli;
}
