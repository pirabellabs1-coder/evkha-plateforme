/** Le livrable suivant, à proposer aux clients d'une commande livrée.
 *
 * Stratégie commerciale du 19/11/2026 : un même projet a besoin des quatre
 * documents, et rien ne proposait le suivant. Cet écran le propose — à la
 * gérante d'abord. Rien ne part seul : elle relit le courriel tel qu'il
 * partira, puis l'envoie ou l'écarte. C'est le modèle de la relance des
 * paniers, juste au-dessus, et pour la même raison : ces personnes sont des
 * clientes, un message de trop coûte plus qu'un message de moins.
 *
 * Le bouton « Envoyer » n'existe QUE dans l'aperçu ouvert : on ne peut pas
 * envoyer un message qu'on n'a pas eu sous les yeux.
 */
import { Fragment, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { adminApi, type SuiteAProposer } from "../api";
import { Icone } from "../icones";
import * as f from "../../espace/format";
import {
  Bandeau,
  Carte,
  ErreurDeChargement,
  Squelette,
  Vide,
} from "../../espace/composants/Interface";

const CLE = ["admin", "suites"] as const;

function Apercu({
  suite,
  envoi,
  onEnvoyer,
}: {
  suite: SuiteAProposer;
  envoi: boolean;
  onEnvoyer: () => void;
}) {
  const { apercu } = suite;
  return (
    <div className="suite-apercu" id={`apercu-${suite.id}`}>
      <p className="carte-note">
        À <strong>{suite.contact}</strong> · Objet : <strong>{apercu.sujet}</strong>
      </p>
      <div className="suite-apercu-corps">
        <p>
          <strong>{apercu.titre}</strong>
        </p>
        {apercu.phrases.map((phrase) => (
          <p key={phrase}>{phrase}</p>
        ))}
        <p>
          <span className="suite-apercu-bouton">{apercu.bouton}</span>
        </p>
        <p className="carte-note">{apercu.pied} Ne plus recevoir ces propositions</p>
      </div>
      <button
        type="button"
        className="bouton bouton-sm"
        disabled={envoi}
        onClick={onEnvoyer}
      >
        {envoi ? "Envoi…" : `Envoyer à ${suite.contact}`}
      </button>
    </div>
  );
}

export function SuitesAProposer() {
  const cache = useQueryClient();
  const [ouverte, setOuverte] = useState<string>("");
  const [erreur, setErreur] = useState("");
  const [fait, setFait] = useState("");

  const { data, isPending, isError, isRefetchError, error } = useQuery({
    queryKey: CLE,
    queryFn: () => adminApi.suitesAProposer(),
  });

  const reussite = (message: string) => () => {
    setErreur("");
    setFait(message);
    setOuverte("");
    void cache.invalidateQueries({ queryKey: CLE });
  };
  const echec = (repli: string) => (cause: unknown) => {
    setFait("");
    setErreur(cause instanceof Error ? cause.message : repli);
    // La liste a pu changer (déjà traitée ailleurs) : on la relit.
    void cache.invalidateQueries({ queryKey: CLE });
  };

  const envoi = useMutation({
    // L'empreinte de l'aperçu affiché : si le message a changé côté serveur
    // depuis, l'envoi est refusé et la liste relue.
    mutationFn: (suite: SuiteAProposer) =>
      adminApi.envoyerLaSuite(suite.id, suite.apercu.empreinte),
    onSuccess: reussite("Proposition envoyée."),
    onError: echec("Envoi impossible."),
  });
  const ecart = useMutation({
    // Comme l'envoi : on écarte ce que la ligne affiche, pas autre chose.
    mutationFn: (suite: SuiteAProposer) =>
      adminApi.ecarterLaSuite(suite.id, suite.apercu.empreinte),
    onSuccess: reussite("Proposition écartée : elle ne sera plus suggérée."),
    onError: echec("Impossible d'écarter cette proposition."),
  });
  const reprise = useMutation({
    mutationFn: (id: string) => adminApi.reprendreLaSuite(id),
    onSuccess: reussite("Proposition remise dans la liste."),
    onError: echec("Impossible de remettre cette proposition dans la liste."),
  });

  const suites = data?.suites ?? [];
  const interrompues = data?.interrompues ?? [];
  const occupe = envoi.isPending || ecart.isPending || reprise.isPending;

  return (
    <Carte
      titre="Livrable suivant à proposer"
      note={`Commandes livrées depuis au moins ${data?.delai_jours ?? 7} jours dont le projet n'a pas encore le document suivant. Relisez le courriel, puis envoyez-le ou écartez-le : rien ne part seul.`}
    >
      {isPending && <Squelette lignes={3} />}
      {/* Une lecture en panne ne se dit jamais « rien à proposer » (règle 1). */}
      {isError && (
        <ErreurDeChargement
          quoi="les propositions de livrable suivant"
          erreur={error}
          perimees={isRefetchError}
        />
      )}
      {erreur && (
        <Bandeau ton="echec" titre="Proposition non traitée">
          {erreur}
        </Bandeau>
      )}
      <p role="status" className="carte-note">
        {fait}
      </p>

      {/* Un envoi arrêté en route ne revient pas seul : le courriel est
          peut-être parti. Il se dit ici, sinon il disparaîtrait en silence. */}
      {interrompues.length > 0 && (
        <Bandeau titre="Envois interrompus">
          <p>
            Ces propositions ont commencé à partir, puis l'envoi s'est arrêté. Vérifiez
            dans la boîte d'envoi si le courriel est arrivé avant de la remettre dans la
            liste.
          </p>
          <ul>
            {interrompues.map((suite) => (
              <li key={suite.id}>
                {suite.organisation || suite.contact} · {suite.propose_libelle} ·{" "}
                {f.dateHeure(suite.depuis)}{" "}
                <button
                  type="button"
                  className="bouton bouton-contour bouton-sm"
                  aria-label={`Remettre dans la liste : ${suite.organisation || suite.contact}`}
                  disabled={occupe}
                  onClick={() => {
                    setErreur("");
                    reprise.mutate(suite.id);
                  }}
                >
                  Remettre dans la liste
                </button>
              </li>
            ))}
          </ul>
        </Bandeau>
      )}

      {data && !isError && suites.length === 0 && (
        <Vide
          icone={<Icone nom="transactions" />}
          titre="Rien à proposer pour l'instant"
          texte="Une commande apparaît ici une semaine après la livraison de son document, si son projet n'a pas encore le suivant."
        />
      )}

      {suites.length > 0 && (
        <div className="tableau-cadre tableau-defile">
          <table className="tableau">
            <thead>
              <tr>
                <th scope="col">Livré le</th>
                <th scope="col">Client</th>
                <th scope="col">Document livré</th>
                <th scope="col">À proposer</th>
                <th scope="col">
                  <span className="visuellement-cache">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {suites.map((suite) => {
                const estOuverte = ouverte === suite.id;
                return (
                  <Fragment key={suite.id}>
                    <tr>
                      <td className="console-tabulaire">{f.date(suite.livre_le)}</td>
                      <td>
                        <strong>{suite.organisation || suite.contact}</strong>
                        {suite.organisation && (
                          <div className="carte-note">{suite.contact}</div>
                        )}
                        {suite.projet && (
                          <div className="carte-note">Projet : {suite.projet}</div>
                        )}
                      </td>
                      <td>{suite.livre_libelle}</td>
                      <td>
                        <strong>{suite.propose_libelle}</strong>
                      </td>
                      <td>
                        <div className="suite-actions">
                          <button
                            type="button"
                            className="bouton bouton-contour bouton-sm"
                            aria-expanded={estOuverte}
                            aria-controls={`apercu-${suite.id}`}
                            onClick={() => setOuverte(estOuverte ? "" : suite.id)}
                          >
                            {estOuverte ? "Fermer l'aperçu" : "Relire le courriel"}
                          </button>
                          <button
                            type="button"
                            className="bouton bouton-contour bouton-sm"
                            disabled={occupe}
                            onClick={() => {
                              setErreur("");
                              ecart.mutate(suite);
                            }}
                          >
                            Écarter
                          </button>
                        </div>
                      </td>
                    </tr>
                    {estOuverte && (
                      <tr>
                        <td colSpan={5}>
                          <Apercu
                            suite={suite}
                            envoi={occupe}
                            onEnvoyer={() => {
                              setErreur("");
                              envoi.mutate(suite);
                            }}
                          />
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Carte>
  );
}
