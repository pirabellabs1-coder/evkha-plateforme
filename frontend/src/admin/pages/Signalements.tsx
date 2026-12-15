/** Les signalements clients, et l'assistance qui va avec (§10.4).
 *
 * ## Ce que cet écran fait, et que l'e-mail ne faisait pas
 *
 * Un problème arrivait dans une boîte, sans numéro, sans statut, sans lien
 * avec le dossier. Ici il porte les trois, et l'écran ajoute le geste qui
 * manquait : ouvrir l'espace du client pour voir ce qu'il voit.
 *
 * ## L'assistance, et sa limite
 *
 * « Ouvrir l'espace » demande au serveur une **vraie session** sur le compte du
 * client, puis pose son jeton dans ce navigateur et va sur `/espace`. Une vue
 * en lecture seule aurait été plus confortable à décrire et n'aurait rien
 * permis de réparer.
 *
 * Ce qui la borne n'est pas dans ce fichier — et c'est le point. Le serveur
 * marque le jeton `assistance` et **refuse** deux familles de routes : celles
 * qui parlent d'argent au prestataire de paiement, et celles qui donnent ou
 * retirent un accès. Si le garde-fou vivait ici, il suffirait d'appeler la
 * route à la main pour souscrire avec la carte d'une cliente.
 *
 * Le compte exact n'est pas recopié ici : il vit dans le décorateur
 * `espace()`, et un test structurel le tient à jour. Une prose qui annonce
 * « les cinq routes » devient fausse le jour où il y en a six — c'est
 * précisément ce qu'un audit a trouvé le 04/09/2026.
 *
 * ## Un avertissement, quand même
 *
 * Poser le jeton d'assistance REMPLACE la session cliente éventuellement
 * ouverte dans ce navigateur. C'est dit avant, pas découvert après : quelqu'un
 * qui utilise aussi son propre espace depuis ce poste en serait déconnecté sans
 * comprendre pourquoi.
 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { adminApi, type SignalementAdmin, type StatutSignalement } from "../api";
import { Icone } from "../icones";
import * as f from "../../espace/format";
import { jeton as jetonEspace } from "../../espace/api";
import {
  Bandeau,
  Carte,
  ErreurDeChargement,
  Pastille,
  Squelette,
  Vide,
} from "../../espace/composants/Interface";

/** Le statut suivant, dans le sens où le travail avance.
 *
 *  Un menu déroulant obligerait à choisir à chaque fois ce que l'on fait neuf
 *  fois sur dix. Le bouton porte donc le geste suivant, et le déroulant reste
 *  pour les cas qui reviennent en arrière.
 */
const SUIVANT: Record<StatutSignalement, StatutSignalement | null> = {
  nouveau: "en_cours",
  en_cours: "traite",
  traite: null,
};

const LIBELLE_SUIVANT: Record<string, string> = {
  en_cours: "Prendre en charge",
  traite: "Marquer traité",
};

export function SignalementsAdmin() {
  const cache = useQueryClient();
  const [erreur, setErreur] = useState("");
  const [filtre, setFiltre] = useState<StatutSignalement | "">("");
  const [reponses, setReponses] = useState<Record<string, string>>({});

  const { data, isPending, isError, isRefetchError, error } = useQuery({
    queryKey: ["admin", "signalements"],
    queryFn: adminApi.signalements,
  });

  const lectureAssistances = useQuery({
    queryKey: ["admin", "assistances"],
    queryFn: adminApi.assistances,
  });
  const { data: ouvertes } = lectureAssistances;

  const traiter = useMutation({
    mutationFn: ({
      id,
      corps,
    }: {
      id: string;
      corps: { statut?: StatutSignalement; reponse?: string };
    }) => adminApi.traiterSignalement(id, corps),
    onSuccess: () => {
      setErreur("");
      void cache.invalidateQueries({ queryKey: ["admin", "signalements"] });
    },
    onError: () => setErreur("Le signalement n'a pas pu être mis à jour."),
  });

  const fermer = useMutation({
    mutationFn: (jetonId: string) => adminApi.fermerAssistance(jetonId),
    onSuccess: () => {
      setErreur("");
      void cache.invalidateQueries({ queryKey: ["admin", "assistances"] });
    },
    onError: () => setErreur("Cette session d'assistance n'a pas pu être fermée."),
  });

  const suppression = useMutation({
    mutationFn: (id: string) => adminApi.supprimerSignalement(id),
    onSuccess: () => {
      setErreur("");
      void cache.invalidateQueries({ queryKey: ["admin", "signalements"] });
    },
    onError: () => setErreur("Ce signalement n'a pas pu être supprimé."),
  });

  const assistance = useMutation({
    mutationFn: (organisationId: string) =>
      adminApi.ouvrirAssistance(organisationId),
    onSuccess: (retour) => {
      // Le jeton part dans le stockage de l'espace client, puis on y va. Une
      // navigation par `window.location` et non par le routeur : le jeton doit
      // être lu au chargement par la garde de `/espace`, et un changement de
      // route interne ne la rejoue pas.
      jetonEspace.ecrire(retour.jeton);
      window.location.href = "/espace";
    },
    // Le motif du serveur d'abord : « accord manquant » et « aucun compte
    // actif » n'appellent pas le même geste.
    onError: (cause) =>
      setErreur(
        cause instanceof Error && cause.message
          ? cause.message
          : "Impossible d'ouvrir l'espace de ce client. A-t-il un compte de connexion actif ?",
      ),
  });

  function ouvrirLEspace(signalement: SignalementAdmin) {
    const confirme = window.confirm(
      `Ouvrir l'espace de ${signalement.organisation} ?\n\n` +
        "Vous arriverez dans son espace comme si vous étiez lui. Aucune " +
        "dépense n'y sera possible, et aucun accès ne pourra y être donné : " +
        "le serveur les refuse depuis une session d'assistance.\n\n" +
        "Le client en est averti par courriel, et la session se ferme d'elle-" +
        "même après quelques heures sans activité.\n\n" +
        "Votre propre session cliente sur ce navigateur, si vous en avez une, " +
        "sera remplacée.",
    );
    if (confirme) assistance.mutate(signalement.organisation_id);
  }

  function supprimerApresConfirmation(signalement: SignalementAdmin) {
    // Une confirmation qui RÉCITE ce qu'on efface, et non un « êtes-vous
    // sûr ? » que personne ne lit. C'est la parole d'un client sur un
    // problème : le seul garde-fou est de la relire avant.
    const confirme = window.confirm(
      `Supprimer définitivement ce signalement de ${signalement.organisation} ?\n\n` +
        `« ${signalement.message.slice(0, 200)} »\n\n` +
        "Cette action est irréversible. Le client ne le verra plus dans son " +
        "espace, et vous ne pourrez plus le retrouver.",
    );
    if (confirme) suppression.mutate(signalement.id);
  }

  const liste = (data?.signalements ?? []).filter(
    (signalement) => !filtre || signalement.statut === filtre,
  );

  return (
    <div className="console-empile">
      {/* Deux lectures, deux bandeaux. Sans le premier, un échec se lisait
          « Aucun signalement — rien n'est remonté des espaces clients » : le
          problème d'un client restait sans réponse derrière un écran vide.
          Sans le second, des sessions d'assistance OUVERTES sur des espaces
          clients disparaissaient de l'écran qui sert à les fermer (audit du
          19/11/2026). */}
      {isError && (
        <ErreurDeChargement quoi="les signalements" erreur={error} perimees={isRefetchError} />
      )}
      {lectureAssistances.isError && (
        <ErreurDeChargement
          quoi="les sessions d'assistance ouvertes"
          erreur={lectureAssistances.error}
          perimees={lectureAssistances.isRefetchError}
        />
      )}
      {erreur && <Bandeau ton="echec">{erreur}</Bandeau>}

      {(ouvertes?.assistances.length ?? 0) > 0 && (
        <Carte
          titre="Sessions d'assistance ouvertes"
          note="Elles se ferment après quelques heures sans activité, jamais pendant que vous travaillez. Fermez celles dont vous n'avez plus besoin."
        >
          <ul className="signalements">
            {(ouvertes?.assistances ?? []).map((session) => (
              <li key={session.id} className="signalement">
                <div className="signalement-tete">
                  <span className="signalement-sujet">{session.compte}</span>
                  <span className="signalement-date">
                    ouverte le {f.dateHeure(session.ouvert_le)}
                    {session.derniere_utilisation
                      ? ` · vue ${f.dateHeure(session.derniere_utilisation)}`
                      : " · jamais utilisée"}
                  </span>
                  <button
                    type="button"
                    className="bouton bouton-discret bouton-sm"
                    onClick={() => fermer.mutate(session.id)}
                    disabled={fermer.isPending}
                  >
                    Fermer
                  </button>
                </div>
              </li>
            ))}
          </ul>
        </Carte>
      )}

      <Carte
        titre="Signalements"
        note={
          data
            ? `${data.a_traiter} à traiter sur ${data.signalements.length}.`
            : undefined
        }
        action={
          <label className="champ">
            <span className="visuellement-cache">Filtrer les signalements par statut</span>
            <select
              className="champ-saisie"
              value={filtre}
              onChange={(evenement) =>
                setFiltre(evenement.target.value as StatutSignalement | "")
              }
            >
              <option value="">Tous les statuts</option>
              {(data?.statuts ?? []).map((statut) => (
                <option key={statut.code} value={statut.code}>
                  {statut.libelle}
                </option>
              ))}
            </select>
          </label>
        }
      >
        {isPending && <Squelette lignes={4} />}
        {/* « Aucun signalement » ne se dit que sur une liste REÇUE et à jour. */}
        {data && !isError && liste.length === 0 && (
          <Vide
            icone={<Icone nom="coche" />}
            titre="Aucun signalement"
            texte="Rien n'est remonté des espaces clients pour ce filtre."
          />
        )}
        {!isPending && liste.length > 0 && (
          <ul className="signalements">
            {liste.map((signalement) => {
              const suivant = SUIVANT[signalement.statut];
              return (
                <li key={signalement.id} className="signalement">
                  <div className="signalement-tete">
                    <span className="signalement-sujet">
                      {signalement.organisation}
                    </span>
                    <Pastille
                      statut={signalement.statut}
                      texte={signalement.statut_libelle}
                    />
                    <span className="signalement-date">
                      {signalement.sujet_libelle} · {signalement.auteur} ·{" "}
                      {f.dateHeure(signalement.cree_le)}
                    </span>
                  </div>

                  <p className="signalement-message">{signalement.message}</p>

                  {signalement.livrable_id && (
                    <p className="signalement-date" style={{ marginTop: "var(--e-2)" }}>
                      Dossier concerné : <code>{signalement.livrable_id}</code>
                    </p>
                  )}

                  <div className="console-gestes" style={{ marginTop: "var(--e-3)" }}>
                    {suivant && (
                      <button
                        type="button"
                        className="bouton bouton-principal bouton-sm"
                        disabled={traiter.isPending}
                        onClick={() =>
                          traiter.mutate({
                            id: signalement.id,
                            corps: {
                              statut: suivant,
                              // La réponse tapée part avec le changement de
                              // statut : deux clics pour un geste unique se
                              // solderaient par un « traité » sans réponse.
                              ...(reponses[signalement.id]
                                ? { reponse: reponses[signalement.id] }
                                : {}),
                            },
                          })
                        }
                      >
                        {LIBELLE_SUIVANT[suivant]}
                      </button>
                    )}
                    <button
                      type="button"
                      className="bouton bouton-contour bouton-sm"
                      onClick={() => ouvrirLEspace(signalement)}
                      disabled={
                        assistance.isPending || !signalement.acces_assistance_accorde
                      }
                      title={
                        signalement.acces_assistance_accorde
                          ? undefined
                          : "Ce client n'a pas autorisé l'accès à son espace."
                      }
                    >
                      Ouvrir l'espace de ce client
                    </button>
                    {!signalement.acces_assistance_accorde && (
                      <span className="carte-note">
                        Accès non autorisé par le client : il peut donner son
                        accord depuis « Mon compte ».
                      </span>
                    )}
                    {signalement.statut === "traite" && (
                      <button
                        type="button"
                        className="bouton bouton-discret bouton-sm"
                        disabled={traiter.isPending}
                        onClick={() =>
                          traiter.mutate({
                            id: signalement.id,
                            corps: { statut: "en_cours" },
                          })
                        }
                      >
                        Rouvrir
                      </button>
                    )}
                    {/* En dernier, loin de « Prendre en charge », et au ton
                        d'échec : c'est l'action qu'on ne veut pas atteindre
                        par erreur, et qui doit se reconnaître avant le clic.
                        La confirmation, elle, récite ce qu'on efface. */}
                    <button
                      type="button"
                      className="bouton bouton-echec bouton-sm"
                      disabled={suppression.isPending}
                      onClick={() => supprimerApresConfirmation(signalement)}
                    >
                      Supprimer
                    </button>
                  </div>

                  <label className="champ" style={{ marginTop: "var(--e-3)" }}>
                    <span className="champ-libelle">
                      Réponse au client (visible dans son espace)
                    </span>
                    <textarea
                      className="champ-saisie champ-zone"
                      rows={2}
                      value={reponses[signalement.id] ?? signalement.reponse}
                      placeholder="Ce que vous avez fait, en une ou deux phrases."
                      onChange={(evenement) =>
                        setReponses((etat) => ({
                          ...etat,
                          [signalement.id]: evenement.target.value,
                        }))
                      }
                      onBlur={(evenement) => {
                        const texte = evenement.target.value;
                        if (texte !== signalement.reponse) {
                          traiter.mutate({
                            id: signalement.id,
                            corps: { reponse: texte },
                          });
                        }
                      }}
                    />
                  </label>
                </li>
              );
            })}
          </ul>
        )}
      </Carte>
    </div>
  );
}
