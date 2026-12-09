/** Le bandeau de consentement à la mesure d'audience (Google Analytics).
 *
 * Monté UNE fois, à la racine du routeur (`GabaritRacine.tsx`), et visible
 * sur les pages publiques seulement : l'espace client et l'administration ne
 * sont pas mesurés. Il ne s'affiche que si le serveur porte un identifiant de
 * mesure, et tant que le visiteur n'a pas fait de choix encore valable — la
 * logique est dans `mesureAudience.ts`.
 *
 * Ce n'est PAS une fenêtre modale : la page reste lisible et utilisable, et le
 * bandeau ne prend pas le focus. Ne rien choisir ne vaut pas accord : rien
 * n'est chargé tant qu'on n'a pas cliqué sur « Accepter ».
 */
import { useEffect, useRef } from "react";
import { useRouterState } from "@tanstack/react-router";

import { CHEMINS } from "./contenuSite";
import {
  TEXTES_DU_BANDEAU,
  choisir,
  demarrerLaMesure,
  estUnePagePublique,
  useMesureAudience,
} from "./mesureAudience";
import "./BandeauCookies.css";

export function BandeauCookies() {
  const chemin = useRouterState({ select: (etat) => etat.location.pathname });
  const publique = estUnePagePublique(chemin);
  const { ouvert } = useMesureAudience();
  const zone = useRef<HTMLElement>(null);
  const visible = publique && ouvert;

  useEffect(() => {
    if (publique) void demarrerLaMesure();
  }, [publique]);

  // Tant qu'il est à l'écran, la page lui réserve sa hauteur : le pied de page
  // et le dernier bouton d'un formulaire restent atteignables, et un élément
  // qui prend le focus en bas d'écran défile au-dessus de lui (WCAG 2.4.11).
  useEffect(() => {
    const element = zone.current;
    if (!visible || !element) return;
    const racine = document.documentElement;
    const reserver = () => {
      const hauteur = `${Math.ceil(element.getBoundingClientRect().height) + 24}px`;
      document.body.style.paddingBottom = hauteur;
      racine.style.scrollPaddingBottom = hauteur;
    };
    reserver();
    const observateur = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(reserver);
    observateur?.observe(element);
    return () => {
      observateur?.disconnect();
      document.body.style.paddingBottom = "";
      racine.style.scrollPaddingBottom = "";
    };
  }, [visible]);

  if (!visible) return null;
  return (
    <section ref={zone} className="cookies-bandeau" aria-label={TEXTES_DU_BANDEAU.nom}>
      <div className="cookies-texte">
        <p className="cookies-titre">{TEXTES_DU_BANDEAU.titre}</p>
        <p>
          {TEXTES_DU_BANDEAU.texte}{" "}
          <a href={CHEMINS.confidentialite}>{TEXTES_DU_BANDEAU.enSavoirPlus}</a>
        </p>
      </div>
      <div className="cookies-choix">
        <button type="button" className="cookies-bouton" onClick={() => choisir("refuse")}>
          {TEXTES_DU_BANDEAU.refuser}
        </button>
        <button type="button" className="cookies-bouton" onClick={() => choisir("accepte")}>
          {TEXTES_DU_BANDEAU.accepter}
        </button>
      </div>
    </section>
  );
}
