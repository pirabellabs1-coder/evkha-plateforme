/** Racine du routeur : les deux espaces portent chacun leur propre coquille.
 *
 * Deux espaces connectés — client et administration — ont chacun la leur
 * (`espace/Coquille.tsx`, `admin/Coquille.tsx`). Les pages publiques, elles,
 * portent le socle du site (`public/Site.css`, racine `.acc`) : elles doivent
 * ressembler au site vitrine, pas à l'application. La racine ne fait donc
 * que rendre l'emplacement de sortie ; l'habillage appartient à chaque page.
 *
 * Le fichier reste séparé de `router.tsx` parce qu'un module qui exporte à la
 * fois un composant et autre chose casse le rafraîchissement à chaud de Vite.
 */
import { Outlet } from "@tanstack/react-router";

import { BandeauCookies } from "./public/BandeauCookies";

/** Le bandeau de consentement est la seule pièce commune : il doit survivre
 *  aux changements de page, sans quoi un choix en cours disparaîtrait. Il ne
 *  s'affiche que sur les pages publiques (`BandeauCookies.tsx`). */
export function GabaritRacine() {
  return (
    <>
      {/* Avant la page dans l'ordre du document : au clavier, on le rencontre
          d'abord, au lieu de tabuler sous lui en bas d'écran. Sa place à
          l'écran ne change pas (position fixe). */}
      <BandeauCookies />
      <Outlet />
    </>
  );
}
