/** Les tags de l'audience (demande de la gérante du 01/12/2026) : les créer,
 * les renommer, les supprimer, les poser sur une liste d'adresses collée, et
 * les choisir contact par contact.
 *
 * Un tag n'inscrit personne et ne désinscrit personne : il dit d'où vient
 * une personne, et sert à n'écrire qu'à une partie de la liste. */
import { useId, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { adminApi, type ContactDeLAudience } from "../../api";
import * as f from "../../../espace/format";
import { Bandeau, Carte, Squelette } from "../../../espace/composants/Interface";
import { CLE_TAGS } from "../lettre/outils";


function message(cause: unknown, repli: string): string {
  return cause instanceof Error && cause.message ? cause.message : repli;
}

export function GestionDesTags() {
  const id = useId();
  const cache = useQueryClient();
  const lecture = useQuery({ queryKey: CLE_TAGS, queryFn: adminApi.tagsDeLAudience });
  const [nom, setNom] = useState("");
  const [cible, setCible] = useState("");
  const [texte, setTexte] = useState("");
  const [retour, setRetour] = useState<{ ton: "succes" | "echec"; texte: string } | null>(null);

  function rafraichir() {
    void cache.invalidateQueries({ queryKey: ["admin", "audience"] });
    void cache.invalidateQueries({ queryKey: ["admin", "lettre"] });
  }
  const echec = (repli: string) => (c: unknown) => setRetour({ ton: "echec", texte: message(c, repli) });

  const creation = useMutation({
    mutationFn: () => adminApi.creerUnTag(nom),
    onSuccess: (t) => {
      setNom("");
      setRetour({ ton: "succes", texte: `Tag « ${t.nom} » prêt.` });
      rafraichir();
    },
    onError: echec("Le tag n'a pas été créé."),
  });
  const renommage = useMutation({
    mutationFn: ({ tagId, nouveau }: { tagId: string; nouveau: string }) =>
      adminApi.renommerUnTag(tagId, nouveau),
    onSuccess: (t) => {
      setRetour({ ton: "succes", texte: `Tag renommé en « ${t.nom} ».` });
      rafraichir();
    },
    onError: echec("Le tag n'a pas été renommé."),
  });
  const suppression = useMutation({
    mutationFn: (tagId: string) => adminApi.supprimerUnTag(tagId),
    onSuccess: () => {
      setRetour({ ton: "succes", texte: "Tag supprimé. Les contacts restent." });
      rafraichir();
    },
    onError: echec("Le tag n'a pas été supprimé."),
  });
  const pose = useMutation({
    mutationFn: (retirer: boolean) => adminApi.poserUnTagParListe(cible, texte, retirer),
    onSuccess: (r, retirer) => {
      const morceaux = [
        `${retirer ? "Retiré de" : "Posé sur"} ${f.nombre(r.contacts)} contact${r.contacts > 1 ? "s" : ""}`,
      ];
      if (r.inconnues) {
        morceaux.push(
          `${f.nombre(r.inconnues)} adresse${r.inconnues > 1 ? "s" : ""} inconnue${r.inconnues > 1 ? "s" : ""} ignorée${r.inconnues > 1 ? "s" : ""} (ajoutez-les d'abord depuis Newsletter › Abonnés)`,
        );
      }
      setRetour({ ton: "succes", texte: `${morceaux.join(" ; ")}.` });
      setTexte("");
      rafraichir();
    },
    onError: echec("Le tag n'a pas été posé."),
  });

  const tags = lecture.data?.tags ?? [];
  return (
    <Carte
      titre="Les tags"
      note="Un tag range les contacts (formation, LegalPlace…) et permet de n'envoyer une newsletter qu'à ceux qui le portent. Il n'inscrit et ne désinscrit personne."
    >
      {retour && <Bandeau ton={retour.ton}>{retour.texte}</Bandeau>}
      {lecture.isPending ? (
        <Squelette lignes={2} />
      ) : tags.length === 0 ? (
        <p className="carte-note">Aucun tag pour l'instant.</p>
      ) : (
        <div className="tableau-cadre tableau-defile">
          <table className="tableau">
            <thead>
              <tr>
                <th scope="col">Tag</th>
                <th scope="col">Contacts</th>
                <th scope="col">Inscrits joignables</th>
                <th scope="col">
                  <span className="visuellement-cache">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {tags.map((t) => (
                <tr key={t.id}>
                  <td>
                    <span className="aud-tag">{t.nom}</span>
                  </td>
                  <td className="console-tabulaire">{f.nombre(t.contacts)}</td>
                  <td className="console-tabulaire">{f.nombre(t.inscrits)}</td>
                  <td>
                    <div className="aud-actions">
                      <button
                        type="button"
                        className="bouton bouton-contour bouton-sm"
                        aria-label={`Renommer le tag ${t.nom}`}
                        disabled={renommage.isPending}
                        onClick={() => {
                          const nouveau = window.prompt("Nouveau nom du tag :", t.nom);
                          if (nouveau && nouveau.trim() && nouveau.trim() !== t.nom) {
                            renommage.mutate({ tagId: t.id, nouveau: nouveau.trim() });
                          }
                        }}
                      >
                        Renommer
                      </button>
                      <button
                        type="button"
                        className="bouton bouton-contour bouton-sm"
                        aria-label={`Supprimer le tag ${t.nom}`}
                        disabled={suppression.isPending}
                        onClick={() => {
                          if (
                            window.confirm(
                              `Supprimer le tag « ${t.nom} » ? Ses ${f.nombre(t.contacts)} contacts restent, seule l'étiquette disparaît.`,
                            )
                          ) {
                            suppression.mutate(t.id);
                          }
                        }}
                      >
                        Supprimer
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <form
        className="aud-tag-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (nom.trim()) creation.mutate();
        }}
      >
        <label className="champ">
          <span className="champ-libelle">Nouveau tag</span>
          <input
            className="champ-saisie"
            value={nom}
            maxLength={60}
            placeholder="formation"
            onChange={(e) => setNom(e.target.value)}
          />
        </label>
        <button
          type="submit"
          className="bouton bouton-principal bouton-sm"
          disabled={creation.isPending || !nom.trim()}
        >
          Créer
        </button>
      </form>

      {tags.length > 0 && (
        <details className="aud-tag-liste">
          <summary>Poser un tag sur une liste d'adresses</summary>
          <div className="aud-tag-liste-corps">
            <label className="champ">
              <span className="champ-libelle">Tag</span>
              <select className="champ-saisie" value={cible} onChange={(e) => setCible(e.target.value)}>
                <option value="">Choisir…</option>
                {tags.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.nom}
                  </option>
                ))}
              </select>
            </label>
            <div className="champ">
              <label className="champ-libelle" htmlFor={`${id}-adresses`}>
                Adresses (une par ligne, ou un export collé)
              </label>
              <textarea
                id={`${id}-adresses`}
                className="champ-saisie"
                rows={4}
                value={texte}
                onChange={(e) => setTexte(e.target.value)}
              />
            </div>
            <div className="aud-actions">
              <button
                type="button"
                className="bouton bouton-principal bouton-sm"
                disabled={pose.isPending || !cible || !texte.includes("@")}
                onClick={() => pose.mutate(false)}
              >
                Poser le tag
              </button>
              <button
                type="button"
                className="bouton bouton-contour bouton-sm"
                disabled={pose.isPending || !cible || !texte.includes("@")}
                onClick={() => pose.mutate(true)}
              >
                Retirer le tag
              </button>
            </div>
          </div>
        </details>
      )}
    </Carte>
  );
}

/** Les tags d'un contact : les pastilles, et un dépli pour les changer. */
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

  return (
    <div className="aud-tags">
      {contact.tags.map((t) => (
        <span key={t.id} className="aud-tag">
          {t.nom}
        </span>
      ))}
      {disponibles.length > 0 && (
        <details className="aud-tags-choix">
          <summary aria-label={`Changer les tags de ${contact.email}`}>
            {contact.tags.length === 0 ? "Ajouter" : "Changer"}
          </summary>
          <fieldset disabled={choix.isPending}>
            <legend className="visuellement-cache">Tags de {contact.email}</legend>
            {disponibles.map((t) => (
              <label key={t.id} className="aud-tag-case">
                <input
                  type="checkbox"
                  checked={portes.includes(t.id)}
                  onChange={(e) =>
                    choix.mutate(
                      e.target.checked ? [...portes, t.id] : portes.filter((x) => x !== t.id),
                    )
                  }
                />
                {t.nom}
              </label>
            ))}
          </fieldset>
        </details>
      )}
    </div>
  );
}
