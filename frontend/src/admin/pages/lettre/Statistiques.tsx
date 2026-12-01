/** Les tags visés par une lettre, et ce qu'elle est devenue une fois partie :
 * ouvertures, clics, qui a cliqué sur quel lien, désinscriptions, rebonds
 * (demande de la gérante du 01/12/2026, « comme sur Systeme.io »).
 *
 * Les chiffres viennent tous de `lettre/suivi.py` côté serveur ; cet écran ne
 * calcule rien, il met en forme. */
import { useQuery } from "@tanstack/react-query";

import { adminApi, type StatistiquesDEnvoi } from "../../api";
import * as f from "../../../espace/format";
import { Chiffre, ErreurDeChargement, Squelette } from "../../../espace/composants/Interface";
import { CLE_TAGS } from "./outils";


function taux(valeur: number | null): string {
  return valeur === null ? "—" : `${valeur.toLocaleString("fr-FR")} %`;
}

/** Tous les inscrits, ou seulement ceux qui portent l'un des tags cochés. */
export function ChoixDesTags({
  choisis,
  changer,
  lectureSeule,
  destinataires,
}: {
  choisis: string[];
  changer: (tags: string[]) => void;
  lectureSeule: boolean;
  destinataires: number | undefined;
}) {
  const lecture = useQuery({ queryKey: CLE_TAGS, queryFn: adminApi.tagsDeLAudience });
  const tags = lecture.data?.tags ?? [];
  const compte =
    destinataires === undefined
      ? null
      : `${f.nombre(destinataires)} destinataire${destinataires > 1 ? "s" : ""}`;

  if (lectureSeule) {
    const noms = tags.filter((t) => choisis.includes(t.id)).map((t) => t.nom);
    return (
      <p className="lt-note">
        <strong>Destinataires :</strong>{" "}
        {choisis.length === 0 ? "toute la liste" : `les inscrits portant ${noms.join(", ")}`}
        {compte && ` (${compte})`}.
      </p>
    );
  }

  return (
    <fieldset className="lt-tags">
      <legend className="champ-libelle">Destinataires</legend>
      {tags.length === 0 ? (
        <p className="lt-note">
          Toute la liste. Pour n'écrire qu'à une partie, créez des tags dans l'écran Audience.
        </p>
      ) : (
        <>
          <p className="lt-note">
            Rien de coché : toute la liste. Sinon, les inscrits qui portent au moins un des tags
            cochés.
          </p>
          <div className="lt-tags-liste">
            {tags.map((t) => (
              <label key={t.id} className="lt-tag-choix">
                <input
                  type="checkbox"
                  checked={choisis.includes(t.id)}
                  onChange={(e) =>
                    changer(
                      e.target.checked ? [...choisis, t.id] : choisis.filter((x) => x !== t.id),
                    )
                  }
                />
                {t.nom}
                <span className="carte-note">({f.nombre(t.inscrits)})</span>
              </label>
            ))}
          </div>
        </>
      )}
      {compte && (
        <p className="lt-note" aria-live="polite">
          <strong>{compte}</strong> si elle partait maintenant.
        </p>
      )}
    </fieldset>
  );
}

/** Les tuiles de chiffres d'une lettre ou d'un message automatique. */
export function TuilesDeStatistiques({ stats }: { stats: StatistiquesDEnvoi }) {
  return (
    <div className="grille-chiffres lt-stats">
      <Chiffre
        libelle="Délivrées"
        valeur={f.nombre(stats.delivres)}
        detail={
          stats.rebonds > 0
            ? `${f.nombre(stats.envoyes)} envoyées, ${f.nombre(stats.rebonds)} rebond${stats.rebonds > 1 ? "s" : ""}`
            : `${f.nombre(stats.envoyes)} envoyées`
        }
        accent
      />
      <Chiffre
        libelle="Ouvertures"
        valeur={taux(stats.taux_ouverture)}
        detail={`${f.nombre(stats.ouvertures_uniques)} personne${stats.ouvertures_uniques > 1 ? "s" : ""}, ${f.nombre(stats.ouvertures)} ouverture${stats.ouvertures > 1 ? "s" : ""}`}
      />
      <Chiffre
        libelle="Clics"
        valeur={taux(stats.taux_clic)}
        detail={`${f.nombre(stats.clics_uniques)} personne${stats.clics_uniques > 1 ? "s" : ""}, ${f.nombre(stats.clics)} clic${stats.clics > 1 ? "s" : ""}`}
      />
      <Chiffre
        libelle="Désinscriptions"
        valeur={f.nombre(stats.desinscriptions)}
        detail={
          stats.plaintes > 0
            ? `${taux(stats.taux_desinscription)} · ${f.nombre(stats.plaintes)} signalement${stats.plaintes > 1 ? "s" : ""} comme indésirable`
            : taux(stats.taux_desinscription)
        }
      />
    </div>
  );
}

function ListeDAdresses({ titre, lignes }: { titre: string; lignes: { email: string; le: string }[] }) {
  if (lignes.length === 0) return null;
  return (
    <details className="lt-depli">
      <summary>
        {titre} ({f.nombre(lignes.length)})
      </summary>
      <ul>
        {lignes.map((l) => (
          <li key={l.email}>
            {l.email} <span className="carte-note">le {f.dateHeure(l.le)}</span>
          </li>
        ))}
      </ul>
    </details>
  );
}

/** Le détail d'une lettre partie : chiffres, liens et qui les a cliqués. */
export function StatistiquesDeLaLettre({ lettreId, enCours }: { lettreId: string; enCours: boolean }) {
  const lecture = useQuery({
    queryKey: ["admin", "lettre", "statistiques", lettreId],
    queryFn: () => adminApi.statistiquesDeLettre(lettreId),
    refetchInterval: enCours ? 15_000 : 60_000,
  });
  if (lecture.isError) {
    return (
      <ErreurDeChargement quoi="les statistiques" erreur={lecture.error} perimees={lecture.isRefetchError} />
    );
  }
  if (!lecture.data) return <Squelette lignes={3} />;
  const d = lecture.data;
  return (
    <section className="lt-statistiques" aria-labelledby={`stats-${lettreId}`}>
      <h3 id={`stats-${lettreId}`}>Statistiques</h3>
      <TuilesDeStatistiques stats={d.statistiques} />
      <p className="lt-note">
        Les ouvertures sont un ordre de grandeur : certaines messageries bloquent les images,
        d'autres (Apple) les chargent toutes d'avance. Les clics, eux, sont des gestes réels.
      </p>

      <h4>Liens cliqués</h4>
      {d.liens.length === 0 ? (
        <p className="lt-note">Aucun clic pour l'instant.</p>
      ) : (
        <div className="tableau-cadre tableau-defile">
          <table className="tableau">
            <thead>
              <tr>
                <th scope="col">Lien</th>
                <th scope="col">Personnes</th>
                <th scope="col">Clics</th>
                <th scope="col">Qui a cliqué</th>
              </tr>
            </thead>
            <tbody>
              {d.liens.map((lien) => (
                <tr key={lien.url}>
                  <td className="lt-url">
                    <a href={lien.url} target="_blank" rel="noopener noreferrer">
                      {lien.url}
                    </a>
                  </td>
                  <td className="console-tabulaire">{f.nombre(lien.clics_uniques)}</td>
                  <td className="console-tabulaire">{f.nombre(lien.clics)}</td>
                  <td>
                    <details className="lt-depli">
                      <summary>Voir les {f.nombre(lien.personnes.length)} adresses</summary>
                      <ul>
                        {lien.personnes.map((p) => (
                          <li key={p.email}>
                            {p.email}
                            {p.clics > 1 && <span className="carte-note"> ({p.clics} clics)</span>}
                          </li>
                        ))}
                      </ul>
                    </details>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <ListeDAdresses titre="Désinscriptions" lignes={d.desinscriptions} />
      <ListeDAdresses titre="Adresses en rebond (plus rien ne leur part)" lignes={d.rebonds} />
      <ListeDAdresses titre="Signalements comme indésirable" lignes={d.plaintes} />
    </section>
  );
}
