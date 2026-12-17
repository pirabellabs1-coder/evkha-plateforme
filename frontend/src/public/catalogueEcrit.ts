/** Les catalogues que le SERVEUR a écrits dans la page avant de l'envoyer.
 *
 * `organisations.prix_ecrits` les pose dans un bloc JSON, par l'assemblage de
 * nginx. L'application s'ouvre donc avec ses prix au lieu de les demander
 * d'abord : plus de « Tarif en cours de chargement… » le temps d'un appel.
 *
 * `null` quand le bloc n'y est pas — écran de l'espace client, développement,
 * API muette au moment d'assembler — ou quand il n'a pas la forme attendue :
 * la page attend alors la réponse du serveur, comme avant. Ce n'est jamais lu
 * comme un catalogue vide (règle 1).
 *
 * Ces données sont celles de l'ARRIVÉE sur le site. `site.useChargement` les
 * affiche, demande quand même le catalogue, et garde la réponse fraîche.
 */
import type { FormationPublique, FormulePublique, LivrablePublic } from "./donnees";
import type { AvisALaUne, ProduitResume } from "./catalogue";

/** Le même identifiant que `prix_ecrits.ID_DU_BLOC` : un test côté serveur
 *  compare les deux. */
export const ID_DU_BLOC = "catalogues-ecrits";

export type CatalogueDeLaBoutique = {
  produits: ProduitResume[];
  themes: string[];
  avis: AvisALaUne[];
};

function lire(nom: string): unknown {
  const bloc = document.getElementById(ID_DU_BLOC);
  if (!bloc?.textContent) return null;
  try {
    const charge = JSON.parse(bloc.textContent) as Record<string, unknown> | null;
    return charge?.[nom] ?? null;
  } catch {
    return null;
  }
}

function liste<T>(nom: string): T[] | null {
  const charge = lire(nom);
  return Array.isArray(charge) ? (charge as T[]) : null;
}

export const livrablesEcrits = () => liste<LivrablePublic>("livrables");
export const formulesEcrites = () => liste<FormulePublique>("formules");
export const formationsEcrites = () => liste<FormationPublique>("formations");

export function boutiqueEcrite(): CatalogueDeLaBoutique | null {
  const charge = lire("boutique") as Partial<CatalogueDeLaBoutique> | null;
  if (!Array.isArray(charge?.produits)) return null;
  return {
    produits: charge.produits,
    themes: Array.isArray(charge.themes) ? charge.themes : [],
    avis: Array.isArray(charge.avis) ? charge.avis : [],
  };
}
