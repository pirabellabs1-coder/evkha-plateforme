/** La fenêtre modale de l'administration, extraite de `pages/Formations.tsx`
 * (09/12/2026) pour servir aussi à l'Audience. */
import { type ReactNode, useId, useLayoutEffect, useRef } from "react";

/** Une fenêtre du langage commun (`console-fenetre`), ouverte par
 *  `showModal()` : le reste de la page devient inerte et Échap ferme.
 *
 *  Elle est montée quand on l'ouvre et démontée quand on la ferme. Le focus
 *  est rendu à ce qui l'avait en l'ouvrant — le bouton « Modifier » de la
 *  leçon, par exemple —, s'il est encore à l'écran.
 *
 *  Un clic sur le voile ne ferme PAS : ces fenêtres portent une saisie, et un
 *  clic à côté la perdrait. */
export function Fenetre({
  titre,
  onFermer,
  verrouillee = false,
  classe,
  children,
}: {
  titre: string;
  onFermer: () => void;
  /** Une classe de plus sur la fenêtre (la feuille imprimable). */
  classe?: string;
  /** Un envoi est en cours : la fenêtre attend sa réponse. */
  verrouillee?: boolean;
  children: ReactNode;
}) {
  const fenetre = useRef<HTMLDialogElement>(null);
  /** Les fermetures que NOUS provoquons au démontage : leur événement
   *  `close` arrive après coup et ne doit pas se lire comme un geste. Le mode
   *  strict de React monte, démonte, puis remonte chaque composant. */
  const fermeturesAIgnorer = useRef(0);
  const idTitre = useId();

  useLayoutEffect(() => {
    const element = fenetre.current;
    if (!element) return;
    const ouvreur =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    // Sans `showModal` (un navigateur ancien), la fenêtre s'ouvre quand même,
    // dans le fil de la page : moins bien, mais la saisie reste possible.
    if (!element.open) {
      if (typeof element.showModal === "function") element.showModal();
      else element.setAttribute("open", "");
    }
    return () => {
      if (element.open) {
        if (typeof element.close === "function") {
          fermeturesAIgnorer.current += 1;
          element.close();
        } else {
          element.removeAttribute("open");
        }
      }
      if (ouvreur?.isConnected) ouvreur.focus();
    };
  }, []);

  return (
    <dialog
      ref={fenetre}
      className={classe ? `console-fenetre frm-fenetre ${classe}` : "console-fenetre frm-fenetre"}
      aria-labelledby={idTitre}
      onCancel={(evenement) => {
        // Échap : c'est l'état de React qui ferme, pas le navigateur.
        evenement.preventDefault();
        if (!verrouillee) onFermer();
      }}
      onClose={() => {
        if (fermeturesAIgnorer.current > 0) {
          fermeturesAIgnorer.current -= 1;
          return;
        }
        // Fermée par le navigateur malgré tout : sous Chrome, un second
        // Échap ferme sans passer par `cancel`.
        if (verrouillee) {
          // Un envoi est en cours : la fenêtre se ROUVRE. Fermée, elle
          // emporterait les champs que la réponse va peut-être refuser.
          const element = fenetre.current;
          if (element && !element.open) {
            if (typeof element.showModal === "function") element.showModal();
            else element.setAttribute("open", "");
          }
          return;
        }
        // Sinon l'état suit : la fenêtre resterait « ouverte » et invisible.
        onFermer();
      }}
    >
      <div className="console-fenetre-corps">
        <h2 id={idTitre} className="carte-titre">
          {titre}
        </h2>
        {children}
      </div>
    </dialog>
  );
}
