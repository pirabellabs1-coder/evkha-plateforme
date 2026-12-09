/** Les factures émises par la plateforme (demande du 07/12/2026).
 *
 * Trois blocs :
 * - les RÉGLAGES : identité du vendeur et régime de TVA par catégorie. Rien
 *   n'est émis tant qu'ils ne sont pas validés — une TVA fausse est pire
 *   qu'une facture absente ;
 * - les FACTURES émises, téléchargeables et renvoyables ;
 * - les PAIEMENTS sans facture (antérieurs à l'activation), à facturer d'un clic.
 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { adminApi, type FactureEmise, type ReglagesFacturation } from "../../api";
import * as f from "../../../espace/format";
import { Bandeau, Carte, Squelette } from "../../../espace/composants/Interface";

const CLE = ["admin", "facturation"] as const;

function enregistrer(blob: Blob, nom: string): void {
  const adresse = URL.createObjectURL(blob);
  const lien = document.createElement("a");
  lien.href = adresse;
  lien.download = nom;
  lien.hidden = true;
  document.body.append(lien);
  lien.click();
  lien.remove();
  window.setTimeout(() => URL.revokeObjectURL(adresse), 10_000);
}

function message(cause: unknown, repli: string): string {
  return cause instanceof Error && cause.message ? cause.message : repli;
}

function FormulaireReglages({ initial }: { initial: ReglagesFacturation }) {
  const cache = useQueryClient();
  const [r, setR] = useState(initial);
  const [retour, setRetour] = useState<{ ton: "succes" | "echec"; texte: string } | null>(null);
  const ecriture = useMutation({
    mutationFn: (activer: boolean | undefined) =>
      adminApi.enregistrerReglagesFacturation({ ...r, ...(activer === undefined ? {} : { active: activer }) }),
    onSuccess: (maj, activer) => {
      setR(maj);
      cache.setQueryData([...CLE, "reglages"], maj);
      void cache.invalidateQueries({ queryKey: [...CLE, "factures"] });
      setRetour({
        ton: "succes",
        texte:
          activer === true
            ? "Facturation activée : chaque nouveau paiement reçoit sa facture, envoyée au client."
            : activer === false
              ? "Facturation suspendue : aucune nouvelle facture n'est émise."
              : "Réglages enregistrés.",
      });
    },
    onError: (c) => setRetour({ ton: "echec", texte: message(c, "Les réglages n'ont pas été enregistrés.") }),
  });
  const champ = (cle: keyof ReglagesFacturation, libelle: string, multiligne = false) => (
    <label className="champ">
      <span className="champ-libelle">{libelle}</span>
      {multiligne ? (
        <textarea
          className="champ-saisie"
          rows={3}
          value={String(r[cle] ?? "")}
          onChange={(e) => setR({ ...r, [cle]: e.target.value })}
        />
      ) : (
        <input
          className="champ-saisie"
          value={String(r[cle] ?? "")}
          onChange={(e) => setR({ ...r, [cle]: e.target.value })}
        />
      )}
    </label>
  );
  const regime = (cle: "regime_etudes" | "regime_formations", libelle: string) => (
    <label className="champ">
      <span className="champ-libelle">{libelle}</span>
      <select
        className="champ-saisie"
        value={r[cle]}
        onChange={(e) => setR({ ...r, [cle]: e.target.value as ReglagesFacturation[typeof cle] })}
      >
        <option value="">À choisir (avec votre comptable)</option>
        {r.regimes.map((x) => (
          <option key={x.valeur} value={x.valeur}>
            {x.libelle}
          </option>
        ))}
      </select>
    </label>
  );

  return (
    <Carte
      titre="Réglages des factures"
      note="Ces informations figurent sur chaque facture. Une facture émise ne change plus : vérifiez-les avant d'activer."
    >
      {retour && <Bandeau ton={retour.ton}>{retour.texte}</Bandeau>}
      {!r.active && r.manques.length > 0 && (
        <Bandeau ton="alerte">À compléter avant d'activer : {r.manques.join(", ")}.</Bandeau>
      )}
      <div className="fac-grille">
        {champ("raison_sociale", "Raison sociale")}
        {champ("forme_juridique", "Forme juridique")}
        {champ("siret", "SIRET")}
        {champ("rcs", "Immatriculation (RCS)")}
        {champ("numero_tva", "N° de TVA intracommunautaire")}
        {champ("email", "E-mail de contact")}
        {champ("adresse", "Adresse", true)}
        {regime("regime_etudes", "TVA des études et abonnements")}
        {regime("regime_formations", "TVA des formations")}
      </div>
      {champ("mentions", "Mentions de bas de facture", true)}
      <div className="fac-gestes">
        <button
          type="button"
          className="bouton bouton-contour"
          disabled={ecriture.isPending}
          onClick={() => ecriture.mutate(undefined)}
        >
          Enregistrer
        </button>
        {r.active ? (
          <button
            type="button"
            className="bouton bouton-echec"
            disabled={ecriture.isPending}
            onClick={() => {
              if (window.confirm("Suspendre l'émission des factures ?")) ecriture.mutate(false);
            }}
          >
            Suspendre la facturation
          </button>
        ) : (
          <button
            type="button"
            className="bouton bouton-principal"
            disabled={ecriture.isPending}
            onClick={() => {
              if (
                window.confirm(
                  "Activer la facturation ? Chaque nouveau paiement recevra une facture numérotée, envoyée au client. Une facture émise ne se modifie plus.",
                )
              ) {
                ecriture.mutate(true);
              }
            }}
          >
            Activer la facturation
          </button>
        )}
        <span className="carte-note">
          {r.active ? `Active depuis le ${f.date(r.active_le)}.` : "Inactive : aucune facture n'est émise."}
        </span>
      </div>
    </Carte>
  );
}

export function SectionFactures() {
  const cache = useQueryClient();
  const [retour, setRetour] = useState<{ ton: "succes" | "echec"; texte: string } | null>(null);
  const reglages = useQuery({ queryKey: [...CLE, "reglages"], queryFn: adminApi.reglagesFacturation });
  const liste = useQuery({ queryKey: [...CLE, "factures"], queryFn: adminApi.factures });
  const rafraichir = () => void cache.invalidateQueries({ queryKey: [...CLE, "factures"] });

  const pdf = useMutation({
    mutationFn: (facture: FactureEmise) => adminApi.pdfDeFacture(facture),
    onSuccess: (fichier) => enregistrer(fichier.blob, fichier.nom),
    onError: (c) => setRetour({ ton: "echec", texte: message(c, "Le PDF n'a pas pu être préparé.") }),
  });
  const emission = useMutation({
    mutationFn: ({ id, forcer }: { id: string; forcer: boolean }) => adminApi.emettreFacture(id, forcer),
    onSuccess: (facture) => {
      rafraichir();
      setRetour({
        ton: facture.envoyee_le ? "succes" : "echec",
        texte: facture.envoyee_le
          ? `Facture ${facture.numero} émise et envoyée à ${facture.email}.`
          : `Facture ${facture.numero} émise, mais pas envoyée : ${facture.erreur_envoi}`,
      });
    },
    onError: (c, { id, forcer }) => {
      const texte = message(c, "La facture n'a pas été émise.");
      // Client établi hors de France : la gérante tranche, en connaissance de cause.
      if (!forcer && texte.includes("hors de France") && window.confirm(`${texte}

Émettre quand même ?`)) {
        emission.mutate({ id, forcer: true });
        return;
      }
      setRetour({ ton: "echec", texte });
    },
  });
  const renvoi = useMutation({
    mutationFn: (id: string) => adminApi.renvoyerFacture(id),
    onSuccess: (facture) => {
      rafraichir();
      setRetour({
        ton: facture.erreur_envoi ? "echec" : "succes",
        texte: facture.erreur_envoi
          ? `Envoi impossible : ${facture.erreur_envoi}`
          : `Facture ${facture.numero} renvoyée à ${facture.email}.`,
      });
    },
    onError: (c) => setRetour({ ton: "echec", texte: message(c, "Le renvoi a échoué.") }),
  });

  const donnees = liste.data;
  return (
    <>
      {reglages.data ? <FormulaireReglages initial={reglages.data} /> : <Squelette lignes={3} />}

      <Carte titre="Factures émises" note="Les plus récentes d'abord. Numérotation continue, par année.">
        {retour && <Bandeau ton={retour.ton}>{retour.texte}</Bandeau>}
        {liste.isPending ? (
          <Squelette lignes={3} />
        ) : !donnees || donnees.factures.length === 0 ? (
          <p className="carte-note">Aucune facture émise pour l'instant.</p>
        ) : (
          <div className="tableau-cadre tableau-defile">
            <table className="tableau">
              <thead>
                <tr>
                  <th scope="col">Numéro</th>
                  <th scope="col">Date</th>
                  <th scope="col">Client</th>
                  <th scope="col">Objet</th>
                  <th scope="col" className="nombre">TTC</th>
                  <th scope="col">Envoi</th>
                  <th scope="col">
                    <span className="visuellement-cache">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {donnees.factures.map((x) => (
                  <tr key={x.id}>
                    <td>
                      <strong>{x.numero}</strong>
                    </td>
                    <td>{f.dateCourte(x.emise_le)}</td>
                    <td>
                      {x.client}
                      <div className="carte-note">{x.email}</div>
                    </td>
                    <td>{x.designation}</td>
                    <td className="nombre">{f.montant(x.total_ttc_cents)}</td>
                    <td>
                      {x.envoyee_le ? (
                        f.dateCourte(x.envoyee_le)
                      ) : (
                        <span className="carte-note">Non envoyée{x.erreur_envoi ? ` : ${x.erreur_envoi}` : ""}</span>
                      )}
                    </td>
                    <td>
                      <div className="fac-actions">
                        <button
                          type="button"
                          className="bouton bouton-contour bouton-sm"
                          disabled={pdf.isPending}
                          aria-label={`Télécharger la facture ${x.numero}`}
                          onClick={() => pdf.mutate(x)}
                        >
                          PDF
                        </button>
                        <button
                          type="button"
                          className="bouton bouton-contour bouton-sm"
                          disabled={renvoi.isPending}
                          aria-label={`Renvoyer la facture ${x.numero}`}
                          onClick={() => renvoi.mutate(x.id)}
                        >
                          Renvoyer
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Carte>

      {donnees && donnees.sans_facture.length > 0 && (
        <Carte
          titre="Paiements sans facture"
          note={
            donnees.reglages_actifs
              ? "Paiements reçus avant l'activation : facturez-les un par un."
              : "Activez la facturation pour pouvoir facturer ces paiements."
          }
        >
          <div className="tableau-cadre tableau-defile">
            <table className="tableau">
              <thead>
                <tr>
                  <th scope="col">Payé le</th>
                  <th scope="col">Client</th>
                  <th scope="col">Objet</th>
                  <th scope="col" className="nombre">TTC</th>
                  <th scope="col">
                    <span className="visuellement-cache">Facturer</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {donnees.sans_facture.map((p) => (
                  <tr key={p.id}>
                    <td>{f.dateCourte(p.paye_le)}</td>
                    <td>{p.client}</td>
                    <td>{p.objet}</td>
                    <td className="nombre">{f.montant(p.montant_cents)}</td>
                    <td>
                      <button
                        type="button"
                        className="bouton bouton-contour bouton-sm"
                        disabled={!donnees.reglages_actifs || emission.isPending}
                        onClick={() => {
                          if (window.confirm(`Émettre et envoyer la facture de ${p.client} ?`)) {
                            emission.mutate({ id: p.id, forcer: false });
                          }
                        }}
                      >
                        Facturer
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Carte>
      )}
    </>
  );
}
