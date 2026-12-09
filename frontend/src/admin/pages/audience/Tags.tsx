/** Les tags de l'audience, présentés comme ceux de Systeme.io (décembre 2026) :
 * « Tags N », une recherche, « + Créer », puis un tableau dont chaque ligne
 * a son menu « … » (voir les contacts, renommer, poser sur une liste,
 * supprimer).
 *
 * Un tag n'inscrit personne et ne désinscrit personne : il dit d'où vient
 * une personne, et sert à n'écrire qu'à une partie de la liste. */
import { useId, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { adminApi, type ContactDeLAudience, type TagDeLAudience } from "../../api";
import { Fenetre } from "../../Fenetre";
import { Icone } from "../../icones";
import * as f from "../../../espace/format";
import { Bandeau, Squelette, Vide } from "../../../espace/composants/Interface";
import { CLE_TAGS } from "../lettre/outils";
import { MenuDeroulant } from "../../MenuDeroulant";

function message(cause: unknown, repli: string): string {
  return cause instanceof Error && cause.message ? cause.message : repli;
}

type Retour = { ton: "succes" | "echec"; texte: string } | null;

/** Créer ou renommer : la même fenêtre, « Nom du tag », Annuler / Créer. */
function FenetreDeNom({
  tag,
  fermer,
  surSucces,
}: {
  /** Absent : création. */
  tag?: TagDeLAudience;
  fermer: () => void;
  surSucces: (texte: string) => void;
}) {
  const id = useId();
  const [nom, setNom] = useState(tag?.nom ?? "");
  const [erreur, setErreur] = useState("");
  const ecriture = useMutation({
    mutationFn: () => (tag ? adminApi.renommerUnTag(tag.id, nom.trim()) : adminApi.creerUnTag(nom.trim())),
    onSuccess: (t) => {
      surSucces(tag ? `Tag renommé en « ${t.nom} ».` : `Tag « ${t.nom} » créé.`);
      fermer();
    },
    onError: (c) => setErreur(message(c, tag ? "Le tag n'a pas été renommé." : "Le tag n'a pas été créé.")),
  });
  const pret = nom.trim() !== "" && nom.trim() !== tag?.nom;
  return (
    <Fenetre titre={tag ? "Renommer le tag" : "Créer un tag"} onFermer={fermer} verrouillee={ecriture.isPending}>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (pret) ecriture.mutate();
        }}
      >
        {erreur && <Bandeau ton="echec">{erreur}</Bandeau>}
        <div className="champ">
          <label className="champ-libelle" htmlFor={`${id}-nom`}>
            Nom du tag
          </label>
          <input
            id={`${id}-nom`}
            className="champ-saisie"
            value={nom}
            maxLength={60}
            placeholder="Nom"
            autoFocus
            onChange={(e) => setNom(e.target.value)}
          />
        </div>
        <div className="console-fenetre-pied">
          <button type="button" className="bouton bouton-contour" onClick={fermer} disabled={ecriture.isPending}>
            Annuler
          </button>
          <button type="submit" className="bouton bouton-principal" disabled={!pret || ecriture.isPending}>
            {tag ? "Renommer" : "Créer"}
          </button>
        </div>
      </form>
    </Fenetre>
  );
}

/** Poser (ou retirer) un tag sur une liste d'adresses collée. */
function FenetreDeListe({
  tag,
  fermer,
  surSucces,
}: {
  tag: TagDeLAudience;
  fermer: () => void;
  surSucces: (texte: string) => void;
}) {
  const id = useId();
  const [texte, setTexte] = useState("");
  const [erreur, setErreur] = useState("");
  const pose = useMutation({
    mutationFn: (retirer: boolean) => adminApi.poserUnTagParListe(tag.id, texte, retirer),
    onSuccess: (r, retirer) => {
      const morceaux = [
        `« ${tag.nom} » ${retirer ? "retiré de" : "posé sur"} ${f.nombre(r.contacts)} contact${r.contacts > 1 ? "s" : ""}`,
      ];
      if (r.inconnues) {
        morceaux.push(
          `${f.nombre(r.inconnues)} adresse${r.inconnues > 1 ? "s" : ""} inconnue${r.inconnues > 1 ? "s" : ""} ignorée${r.inconnues > 1 ? "s" : ""} (importez-les d'abord depuis l'onglet Contacts)`,
        );
      }
      surSucces(`${morceaux.join(" ; ")}.`);
      fermer();
    },
    onError: (c) => setErreur(message(c, "Le tag n'a pas été posé.")),
  });
  return (
    <Fenetre titre={`Tag « ${tag.nom} » sur une liste`} onFermer={fermer} verrouillee={pose.isPending}>
      {erreur && <Bandeau ton="echec">{erreur}</Bandeau>}
      <div className="champ">
        <label className="champ-libelle" htmlFor={`${id}-adresses`}>
          Adresses (une par ligne, ou un export collé)
        </label>
        <textarea
          id={`${id}-adresses`}
          className="champ-saisie"
          rows={6}
          value={texte}
          onChange={(e) => setTexte(e.target.value)}
        />
      </div>
      <div className="console-fenetre-pied">
        <button
          type="button"
          className="bouton bouton-contour"
          disabled={pose.isPending || !texte.includes("@")}
          onClick={() => pose.mutate(true)}
        >
          Retirer le tag
        </button>
        <button
          type="button"
          className="bouton bouton-principal"
          disabled={pose.isPending || !texte.includes("@")}
          onClick={() => pose.mutate(false)}
        >
          Poser le tag
        </button>
      </div>
    </Fenetre>
  );
}

export function ListeDesTags({ voirLesContacts }: { voirLesContacts: (tagId: string) => void }) {
  const cache = useQueryClient();
  const lecture = useQuery({ queryKey: CLE_TAGS, queryFn: adminApi.tagsDeLAudience });
  const [recherche, setRecherche] = useState("");
  const [retour, setRetour] = useState<Retour>(null);
  const [fenetre, setFenetre] = useState<
    { type: "creer" } | { type: "renommer"; tag: TagDeLAudience } | { type: "liste"; tag: TagDeLAudience } | null
  >(null);

  function rafraichir() {
    void cache.invalidateQueries({ queryKey: ["admin", "audience"] });
    void cache.invalidateQueries({ queryKey: ["admin", "lettre"] });
  }
  const reussir = (texte: string) => {
    setRetour({ ton: "succes", texte });
    rafraichir();
  };
  const suppression = useMutation({
    mutationFn: (tag: TagDeLAudience) => adminApi.supprimerUnTag(tag.id),
    onSuccess: (_, tag) => reussir(`Tag « ${tag.nom} » supprimé. Ses contacts restent.`),
    onError: (c) => setRetour({ ton: "echec", texte: message(c, "Le tag n'a pas été supprimé.") }),
  });

  const tous = lecture.data?.tags ?? [];
  const filtre = recherche.trim().toLowerCase();
  const tags = filtre ? tous.filter((t) => t.nom.toLowerCase().includes(filtre)) : tous;

  return (
    <section className="aud-principal aud-seul" aria-label="Tags">
      <div className="aud-entete">
        <div className="aud-entete-gauche">
          <h2 className="aud-titre">
            Tags <span className="aud-compte">{f.nombre(tous.length)}</span>
          </h2>
          <label className="aud-recherche">
            <Icone nom="recherche" taille={16} />
            <input
              type="search"
              className="champ-saisie"
              placeholder="Chercher"
              aria-label="Chercher un tag"
              value={recherche}
              onChange={(e) => setRecherche(e.target.value)}
              autoComplete="off"
            />
          </label>
        </div>
        <button type="button" className="bouton bouton-principal bouton-sm" onClick={() => setFenetre({ type: "creer" })}>
          <Icone nom="plus" taille={16} /> Créer
        </button>
      </div>

      {retour && <Bandeau ton={retour.ton}>{retour.texte}</Bandeau>}

      <div className="aud-tableau">
        {lecture.isPending ? (
          <Squelette lignes={3} />
        ) : tags.length === 0 ? (
          <Vide
            icone={<Icone nom="audience" />}
            titre={tous.length > 0 ? "Aucun tag ne correspond" : "Aucun tag pour l'instant"}
            texte="Un tag range les contacts (formation, LegalPlace…) et permet de n'envoyer une newsletter qu'à ceux qui le portent."
          />
        ) : (
          <table className="tableau aud-table">
            <thead>
              <tr>
                <th scope="col">Nom du tag</th>
                <th scope="col" className="nombre">
                  Contacts
                </th>
                <th scope="col" className="nombre">
                  Abonnés joignables
                </th>
                <th scope="col" className="aud-col-actions">
                  <span className="visuellement-cache">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {tags.map((t) => (
                <tr key={t.id}>
                  <td>
                    <span className="aud-pastille">{t.nom}</span>
                  </td>
                  <td className="nombre console-tabulaire">{f.nombre(t.contacts)}</td>
                  <td className="nombre console-tabulaire">{f.nombre(t.inscrits)}</td>
                  <td className="aud-col-actions">
                    <MenuDeroulant
                      classeBouton="aud-trois-points"
                      etiquette={`Actions pour le tag ${t.nom}`}
                      bouton={<span aria-hidden="true">•••</span>}
                      actions={[
                        { libelle: "Voir les contacts", surClic: () => voirLesContacts(t.id) },
                        {
                          libelle: "Renommer",
                          etiquette: `Renommer le tag ${t.nom}`,
                          surClic: () => setFenetre({ type: "renommer", tag: t }),
                        },
                        { libelle: "Poser sur une liste d'adresses", surClic: () => setFenetre({ type: "liste", tag: t }) },
                        {
                          libelle: "Supprimer",
                          etiquette: `Supprimer le tag ${t.nom}`,
                          danger: true,
                          desactive: suppression.isPending,
                          surClic: () => {
                            if (
                              window.confirm(
                                `Supprimer le tag « ${t.nom} » ? Ses ${f.nombre(t.contacts)} contacts restent, seule l'étiquette disparaît.`,
                              )
                            ) {
                              suppression.mutate(t);
                            }
                          },
                        },
                      ]}
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {fenetre?.type === "creer" && <FenetreDeNom fermer={() => setFenetre(null)} surSucces={reussir} />}
      {fenetre?.type === "renommer" && (
        <FenetreDeNom tag={fenetre.tag} fermer={() => setFenetre(null)} surSucces={reussir} />
      )}
      {fenetre?.type === "liste" && (
        <FenetreDeListe tag={fenetre.tag} fermer={() => setFenetre(null)} surSucces={reussir} />
      )}
    </section>
  );
}

/** Les tags d'un contact, en cases à cocher (fenêtre « Modifier les tags »). */
export function TagsDuContact({
  contact,
  surErreur,
}: {
  contact: ContactDeLAudience;
  surErreur: (texte: string) => void;
}) {
  const cache = useQueryClient();
  const tous = useQuery({ queryKey: CLE_TAGS, queryFn: adminApi.tagsDeLAudience });
  const choix = useMutation({
    mutationFn: (tags: string[]) => adminApi.tagsDuContact(contact.id, tags),
    // La mutation reste « en cours » jusqu'au rechargement : la case suivante
    // part de la liste à jour, pas de celle d'avant (sinon un PUT efface l'autre).
    onSuccess: () => cache.invalidateQueries({ queryKey: ["admin", "audience"] }),
    onError: (c) => surErreur(message(c, "Les tags n'ont pas été enregistrés.")),
  });
  const portes = contact.tags.map((t) => t.id);
  const disponibles = tous.data?.tags ?? [];

  if (tous.isPending) return <Squelette lignes={2} />;
  if (disponibles.length === 0) {
    return <p className="carte-note">Aucun tag pour l'instant : créez-en un dans l'onglet Tags.</p>;
  }
  return (
    <fieldset className="aud-tags-cases" disabled={choix.isPending}>
      <legend className="visuellement-cache">Tags de {contact.email}</legend>
      {disponibles.map((t) => (
        <label key={t.id} className="aud-tag-case">
          <input
            type="checkbox"
            checked={portes.includes(t.id)}
            onChange={(e) =>
              choix.mutate(e.target.checked ? [...portes, t.id] : portes.filter((x) => x !== t.id))
            }
          />
          <span className="aud-pastille">{t.nom}</span>
        </label>
      ))}
    </fieldset>
  );
}
