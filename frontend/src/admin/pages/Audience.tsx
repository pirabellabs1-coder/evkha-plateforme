/** L'audience du site, présentée comme Systeme.io (décembre 2026) : deux
 * onglets, « Contacts » et « Tags ».
 *
 * Les adresses viennent des ressources gratuites, de l'inscription à la
 * newsletter et des listes importées (24/11/2026). Les gestes :
 * - LIRE, FILTRER (email, tag, date d'ajout, newsletter, provenance) ;
 * - AJOUTER un contact ou IMPORTER une liste, consentement attesté ;
 * - RANGER par tags, un contact ou une sélection à la fois ;
 * - EXPORTER en fichier pour un tableur ;
 * - DÉSINSCRIRE (l'historique reste) ou EFFACER (RGPD, sans retour).
 *
 * Rien ne s'envoie d'ici. Ces lignes portent des adresses personnelles :
 * aucune n'est gardée par le navigateur (`no-store` côté serveur). */
import { useState } from "react";

import { ListeDesContacts, type FiltreDeTag } from "./audience/Contacts";
import { ListeDesTags } from "./audience/Tags";
import "./Audience.css";

type Onglet = "contacts" | "tags";

export function AudienceAdmin() {
  const [onglet, setOnglet] = useState<Onglet>("contacts");
  /** « Voir les contacts » d'un tag : l'onglet Contacts s'ouvre filtré. */
  const [depart, setDepart] = useState<{ cle: number; filtre: FiltreDeTag } | null>(null);

  return (
    <>
      <nav className="console-onglets" aria-label="Sections de l'audience">
        {(
          [
            ["contacts", "Contacts"],
            ["tags", "Tags"],
          ] as const
        ).map(([cle, libelle]) => (
          <button
            key={cle}
            type="button"
            className={`console-onglet${onglet === cle ? " actif" : ""}`}
            aria-pressed={onglet === cle}
            onClick={() => {
              // Un retour à la main sur Contacts repart sans le filtre
              // posé par « Voir les contacts ».
              if (cle !== onglet) setDepart(null);
              setOnglet(cle);
            }}
          >
            {libelle}
          </button>
        ))}
      </nav>
      {onglet === "contacts" ? (
        <ListeDesContacts key={depart?.cle ?? 0} filtreInitial={depart?.filtre} />
      ) : (
        <ListeDesTags
          voirLesContacts={(tag) => {
            setDepart({ cle: Date.now(), filtre: { mode: "avec", tag } });
            setOnglet("contacts");
          }}
        />
      )}
    </>
  );
}
