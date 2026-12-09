/** Un bouton qui ouvre une courte liste d'actions, à la manière de
 * Systeme.io (« Ajouter des contacts ▾ », « … » d'une ligne).
 *
 * Motif « disclosure » (pas un menu ARIA) : le bouton porte `aria-expanded`,
 * Échap referme et rend le focus au bouton, un clic ou un Tab ailleurs
 * referme. Les actions sont de
 * vrais boutons, rendus seulement menu ouvert. */
import { type ReactNode, useEffect, useId, useRef, useState } from "react";

import "./MenuDeroulant.css";

export interface ActionDeMenu {
  libelle: string;
  surClic: () => void;
  /** Rouge : ce qui efface. */
  danger?: boolean;
  desactive?: boolean;
  /** Nom accessible, quand le libellé seul ne dit pas sur quoi il agit. */
  etiquette?: string;
}

export function MenuDeroulant({
  bouton,
  etiquette,
  actions,
  classeBouton = "bouton bouton-contour bouton-sm",
  aDroite = true,
}: {
  bouton: ReactNode;
  /** Nom accessible du bouton (obligatoire pour « … »). */
  etiquette?: string;
  actions: ActionDeMenu[];
  classeBouton?: string;
  aDroite?: boolean;
}) {
  const [ouvert, setOuvert] = useState(false);
  const racine = useRef<HTMLDivElement>(null);
  const declencheur = useRef<HTMLButtonElement>(null);
  const id = useId();

  useEffect(() => {
    if (!ouvert) return;
    const ailleurs = (e: MouseEvent) => {
      if (racine.current && !racine.current.contains(e.target as Node)) setOuvert(false);
    };
    const touche = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOuvert(false);
        declencheur.current?.focus();
      }
    };
    // Tab hors du menu le referme aussi.
    const sortie = (e: FocusEvent) => {
      if (racine.current && !racine.current.contains(e.relatedTarget as Node | null)) setOuvert(false);
    };
    const element = racine.current;
    document.addEventListener("mousedown", ailleurs);
    document.addEventListener("keydown", touche);
    element?.addEventListener("focusout", sortie);
    return () => {
      document.removeEventListener("mousedown", ailleurs);
      document.removeEventListener("keydown", touche);
      element?.removeEventListener("focusout", sortie);
    };
  }, [ouvert]);

  return (
    <div className="aud-menu" ref={racine}>
      <button
        ref={declencheur}
        type="button"
        className={classeBouton}
        aria-expanded={ouvert}
        aria-controls={ouvert ? id : undefined}
        aria-label={etiquette}
        onClick={() => setOuvert((o) => !o)}
      >
        {bouton}
      </button>
      {ouvert && (
        <ul id={id} className={`aud-menu-liste${aDroite ? " aud-menu-droite" : ""}`}>
          {actions.map((a) => (
            <li key={a.libelle}>
              <button
                type="button"
                className={a.danger ? "aud-menu-action aud-menu-danger" : "aud-menu-action"}
                disabled={a.desactive}
                aria-label={a.etiquette}
                onClick={() => {
                  // Le focus revient au bouton AVANT que la liste disparaisse :
                  // la fenêtre qui s'ouvre le rendra là en se fermant.
                  declencheur.current?.focus();
                  setOuvert(false);
                  a.surClic();
                }}
              >
                {a.libelle}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
