/** Les factures de l'organisation, émises à chaque paiement (07/12/2026).
 * Chacune se télécharge en PDF ; le même document est envoyé par courriel. */
import { useMutation, useQuery } from "@tanstack/react-query";

import { espaceApi, type FactureEmise } from "../api";
import * as f from "../format";
import { Bandeau, Carte, Squelette } from "./Interface";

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

export function MesFactures() {
  const lecture = useQuery({ queryKey: ["espace", "factures"], queryFn: espaceApi.factures });
  const telechargement = useMutation({
    mutationFn: (facture: FactureEmise) => espaceApi.pdfDeFacture(facture),
    onSuccess: (fichier) => enregistrer(fichier.blob, fichier.nom),
  });
  const factures = lecture.data?.factures ?? [];

  return (
    <Carte titre="Mes factures" note="Une facture à chaque paiement, envoyée aussi par e-mail.">
      {telechargement.isError && (
        <Bandeau ton="echec">La facture n'a pas pu être téléchargée. Réessayez.</Bandeau>
      )}
      {lecture.isPending ? (
        <Squelette lignes={2} />
      ) : lecture.isError ? (
        <Bandeau ton="echec">Vos factures n'ont pas pu être chargées. Réessayez plus tard.</Bandeau>
      ) : factures.length === 0 ? (
        <p className="carte-note">Aucune facture pour l'instant.</p>
      ) : (
        <div className="tableau-cadre tableau-defile">
          <table className="tableau">
            <thead>
              <tr>
                <th scope="col">Numéro</th>
                <th scope="col">Date</th>
                <th scope="col">Objet</th>
                <th scope="col" className="nombre">
                  Montant TTC
                </th>
                <th scope="col">
                  <span className="visuellement-cache">Télécharger</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {factures.map((facture) => (
                <tr key={facture.id}>
                  <td>
                    <strong>{facture.numero}</strong>
                  </td>
                  <td>{f.date(facture.emise_le)}</td>
                  <td>{facture.designation}</td>
                  <td className="nombre">{f.montant(facture.total_ttc_cents)}</td>
                  <td>
                    <button
                      type="button"
                      className="bouton bouton-contour bouton-sm"
                      disabled={telechargement.isPending}
                      aria-label={`Télécharger la facture ${facture.numero}`}
                      onClick={() => telechargement.mutate(facture)}
                    >
                      PDF
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Carte>
  );
}
