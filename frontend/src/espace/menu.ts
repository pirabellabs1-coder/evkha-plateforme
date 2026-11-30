/** Quelles entrées du menu de l'espace une organisation voit.
 *
 *  Deux marques possibles sur une entrée :
 *  - `abonnesSeuls` : un achat à l'unité n'a pas de portefeuille ;
 *  - `horsMarqueParClient` : absente quand la marque vient de chaque fiche
 *    client (`marque_par_fiche_client`) — « Ma marque », pour l'organisation
 *    de la gérante (30/11/2026). */
export function entreeVisible(
  entree: Readonly<Record<string, unknown>>,
  contexte: { estAbonne: boolean; marqueParClient: boolean },
): boolean {
  if (entree.abonnesSeuls === true && !contexte.estAbonne) return false;
  if (entree.horsMarqueParClient === true && contexte.marqueParClient) return false;
  return true;
}
