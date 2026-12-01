/** Les réponses des prospects, relevées dans la boîte de la prospection
 * (demande du 01/12/2026).
 *
 * Le serveur relève la boîte toutes les cinq minutes, rattache chaque réponse
 * au prospect qui a écrit et arrête ses relances. Ici, la gérante lit la
 * réponse, demande à l'agent de proposer la suite (un appel facturé, donc une
 * confirmation), puis valide ce brouillon dans « À valider » : rien ne part
 * d'ici. */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { apiProspection as api, type ReponseProspect } from "../../apiProspection";
import { Bandeau, Carte, Pastille, Squelette, Vide } from "../../../espace/composants/Interface";
import * as f from "../../../espace/format";

function message(cause: unknown, repli: string): string {
  return cause instanceof Error && cause.message ? cause.message : repli;
}

function FicheDeReponse({
  reponse,
  allerValider,
  signaler,
}: {
  reponse: ReponseProspect;
  allerValider: () => void;
  signaler: (ton: "succes" | "echec", texte: string) => void;
}) {
  const cache = useQueryClient();
  const [choix, setChoix] = useState("");
  const [changer, setChanger] = useState(false);
  const rafraichir = () => {
    void cache.invalidateQueries({ queryKey: ["prospection"] });
  };
  const prospects = useQuery({
    queryKey: ["prospection", "prospects", "tous"],
    queryFn: () => api.prospects(),
    enabled: reponse.prospect_id === null || changer,
  });

  const proposition = useMutation({
    mutationFn: () => api.proposerLaSuite(reponse.id),
    onSuccess: (maj) => {
      rafraichir();
      signaler(
        "succes",
        maj.suites.some((s) => s.statut === "brouillon")
          ? "Une réponse est proposée : relisez-la et validez-la dans « À valider »."
          : `Réponse lue (${maj.categorie_libelle.toLowerCase()}) : rien à envoyer.`,
      );
    },
    onError: (c) => signaler("echec", message(c, "L'agent n'a pas pu lire la réponse.")),
  });
  const traitement = useMutation({
    mutationFn: (traitee: boolean) => api.traiterLaReponse(reponse.id, traitee),
    onSuccess: rafraichir,
    onError: (c) => signaler("echec", message(c, "La réponse n'a pas été classée.")),
  });
  const rattachement = useMutation({
    mutationFn: (prospectId: string) => api.rattacherLaReponse(reponse.id, prospectId),
    onSuccess: (maj) => {
      rafraichir();
      setChanger(false);
      signaler("succes", `Rattachée à ${maj.prospect_nom} : ses relances sont arrêtées.`);
    },
    onError: (c) => signaler("echec", message(c, "Le rattachement a échoué.")),
  });

  const brouillon = reponse.suites.find((s) => s.statut === "brouillon" || s.statut === "valide");

  return (
    <article className="pr-reponse">
      <header className="pr-reponse-tete">
        <div>
          <strong>{reponse.prospect_nom || reponse.nom_expediteur || reponse.expediteur}</strong>
          <div className="carte-note">
            {reponse.expediteur} · {f.dateHeure(reponse.recue_le)}
            {reponse.message_objet && <> · en réponse à « {reponse.message_objet} »</>}
          </div>
        </div>
        <div className="pr-reponse-pastilles">
          {reponse.automatique && <Pastille statut="pending" texte="Réponse automatique" />}
          {reponse.categorie_libelle && <Pastille statut="running" texte={reponse.categorie_libelle} />}
          {reponse.traitee_le && <Pastille statut="done" texte="Traitée" />}
        </div>
      </header>

      {reponse.resume && (
        <p className="pr-reponse-resume">
          <strong>En bref :</strong> {reponse.resume}
        </p>
      )}
      {reponse.authentifiee === false && (
        <p className="carte-note">
          Le serveur de réception signale un expéditeur possiblement usurpé : cette réponse n'a
          arrêté aucune relance. Vérifiez-la avant d'agir.
        </p>
      )}
      <blockquote className="pr-reponse-texte">{reponse.texte || "(message sans texte)"}</blockquote>

      {!reponse.automatique && (reponse.prospect_id === null || changer) && (
        <div className="pr-reponse-rattacher">
          <label className="champ">
            <span className="champ-libelle">
              {reponse.prospect_id === null
                ? "Adresse inconnue : de quel prospect vient cette réponse ?"
                : "Rattacher cette réponse à un autre prospect"}
            </span>
            <select className="champ-saisie" value={choix} onChange={(e) => setChoix(e.target.value)}>
              <option value="">Choisir un prospect…</option>
              {[...(prospects.data ?? [])]
                .sort((a, b) => a.raison_sociale.localeCompare(b.raison_sociale, "fr"))
                .map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.raison_sociale}
                    {p.email ? ` (${p.email})` : ""}
                  </option>
                ))}
            </select>
          </label>
          <button
            type="button"
            className="bouton bouton-contour bouton-sm"
            disabled={!choix || rattachement.isPending}
            onClick={() => rattachement.mutate(choix)}
          >
            Rattacher
          </button>
        </div>
      )}
      {!reponse.automatique && reponse.prospect_id !== null && !changer && (
        <button type="button" className="pr-lien" onClick={() => setChanger(true)}>
          Ce n'est pas le bon prospect ?
        </button>
      )}

      <div className="pr-reponse-gestes">
        {!reponse.automatique && reponse.prospect_id !== null && (
          <button
            type="button"
            className="bouton bouton-principal bouton-sm"
            disabled={proposition.isPending}
            onClick={() => {
              if (
                window.confirm(
                  "L'agent va lire cette réponse et proposer une suite en brouillon. Cet appel au modèle est facturé (quelques centimes). Continuer ?",
                )
              ) {
                proposition.mutate();
              }
            }}
          >
            {proposition.isPending
              ? "Lecture…"
              : reponse.analysee_le
                ? "Proposer une autre suite"
                : "Proposer la suite"}
          </button>
        )}
        {brouillon && (
          <button type="button" className="bouton bouton-contour bouton-sm" onClick={allerValider}>
            Voir la réponse proposée
          </button>
        )}
        <button
          type="button"
          className="bouton bouton-contour bouton-sm"
          disabled={traitement.isPending}
          onClick={() => traitement.mutate(!reponse.traitee_le)}
        >
          {reponse.traitee_le ? "Remettre à traiter" : "Marquer comme traitée"}
        </button>
      </div>
    </article>
  );
}

export function VueReponses({ allerValider }: { allerValider: () => void }) {
  const cache = useQueryClient();
  const [toutes, setToutes] = useState(false);
  const [retour, setRetour] = useState<{ ton: "succes" | "echec"; texte: string } | null>(null);
  const lecture = useQuery({
    queryKey: ["prospection", "reponses", toutes],
    queryFn: () => api.reponses(toutes),
    refetchInterval: 60_000,
  });
  const releve = useMutation({
    mutationFn: api.releverLaBoite,
    onSuccess: () => {
      setRetour({
        ton: "succes",
        texte: "Relevé lancé : les nouvelles réponses apparaissent dans moins d'une minute.",
      });
      window.setTimeout(() => void cache.invalidateQueries({ queryKey: ["prospection"] }), 20_000);
    },
    onError: (c) => setRetour({ ton: "echec", texte: message(c, "Le relevé a échoué.") }),
  });

  const boite = lecture.data?.boite;
  const dernier = boite?.dernier_releve;
  const liste = lecture.data?.reponses ?? [];

  return (
    <>
      {boite && !boite.configuree && (
        <Bandeau ton="alerte">
          La boîte de la prospection n'est pas encore branchée : créez l'adresse chez IONOS, puis
          renseignez-la avec son mot de passe dans Coolify (EVKHA_PROSPECTION_EMAIL et
          EVKHA_PROSPECTION_IMAP_PASSWORD). Les réponses apparaîtront ici d'elles-mêmes.
        </Bandeau>
      )}
      {dernier?.erreur && (
        <Bandeau ton="echec">Le dernier relevé de la boîte a échoué : {dernier.erreur}</Bandeau>
      )}
      {retour && <Bandeau ton={retour.ton}>{retour.texte}</Bandeau>}

      <Carte
        titre="Les réponses des prospects"
        note={
          boite?.configuree
            ? `Boîte ${boite.adresse}, relevée toutes les cinq minutes${dernier?.le ? ` (dernier relevé : ${f.dateHeure(dernier.le)})` : ""}. Une réponse arrête les relances du prospect.`
            : "Une réponse arrête les relances du prospect ; l'agent propose la suite, que vous validez."
        }
        action={
          <div className="pr-reponses-actions">
            <label className="pr-bascule">
              <input type="checkbox" checked={toutes} onChange={(e) => setToutes(e.target.checked)} />
              Voir aussi les traitées
            </label>
            <button
              type="button"
              className="bouton bouton-contour bouton-sm"
              disabled={!boite?.configuree || releve.isPending}
              onClick={() => releve.mutate()}
            >
              {releve.isPending ? "Relevé…" : "Relever maintenant"}
            </button>
          </div>
        }
      >
        {lecture.isPending ? (
          <Squelette lignes={3} />
        ) : liste.length === 0 ? (
          <Vide
            titre={toutes ? "Aucune réponse pour l'instant" : "Aucune réponse à traiter"}
            texte="Quand un prospect répond à un e-mail de prospection, sa réponse arrive ici."
          />
        ) : (
          <div className="pr-reponses">
            {liste.map((r) => (
              <FicheDeReponse
                key={r.id}
                reponse={r}
                allerValider={allerValider}
                signaler={(ton, texte) => setRetour({ ton, texte })}
              />
            ))}
          </div>
        )}
      </Carte>
    </>
  );
}
