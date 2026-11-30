/** Organisations : formule, solde, consommation, volumes, et actions (§10.2).
 *
 * Doter un compte, le suspendre, le réactiver se faisaient jusqu'ici dans
 * l'administration Django. C'est le seul écran du produit que personne n'a
 * choisi : il n'a pas la charte, expose tous les modèles sans distinction, et
 * oblige à comprendre la structure de la base pour créditer un client.
 */
import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { adminApi, type OrganisationSupervision } from "../api";
import { Icone } from "../icones";
import * as f from "../../espace/format";
import {
  Bandeau,
  Carte,
  Champ,
  Chiffre,
  ErreurDeChargement,
  Pastille,
  Squelette,
  Vide,
} from "../../espace/composants/Interface";

type Tri = "nom" | "consommation" | "documents" | "solde";

/** Dotation et suspension pour une organisation.
 *
 * Le motif est **obligatoire** dans les deux cas : le §11 exige que chaque
 * mouvement de crédit soit journalisé avec le sien, et une suspension sans
 * raison enregistrée devient ingérable trois mois plus tard.
 */
function ActionsOrganisation({
  organisation,
  onFait,
  onErreur,
}: {
  organisation: OrganisationSupervision;
  onFait: () => void;
  onErreur: (message: string) => void;
}) {
  const [ouvert, setOuvert] = useState(false);
  const [quantite, setQuantite] = useState("1");
  const [motif, setMotif] = useState("");

  const echec = (cause: unknown) =>
    onErreur(cause instanceof Error ? cause.message : "Action impossible.");

  const reussite = () => {
    setMotif("");
    setOuvert(false);
    onFait();
  };

  const dotation = useMutation({
    mutationFn: () =>
      adminApi.doter(organisation.id, {
        quantite: Number(quantite),
        motif: motif.trim(),
      }),
    onSuccess: reussite,
    onError: echec,
  });

  const statut = useMutation({
    mutationFn: (action: "suspendre" | "reactiver") =>
      adminApi.basculerStatut(organisation.id, {
        action,
        motif: motif.trim() || "Sans motif précisé",
      }),
    onSuccess: reussite,
    onError: echec,
  });

  // L'organisation de la gérante (30/11/2026) : sa marque vient de chaque
  // fiche client, et « Ma marque » disparaît de son espace. Les autres
  // abonnés la gardent : désactivé par défaut.
  const marqueParClient = useMutation({
    mutationFn: (actif: boolean) => adminApi.basculerMarqueParClient(organisation.id, actif),
    onSuccess: reussite,
    onError: echec,
  });

  /**
   * Résiliation depuis l'administration, sans passer par une demande client.
   *
   * Le 09/08/2026, le tableau de bord annonçait 189 € de revenu récurrent alors
   * qu'aucun client ne payait : un compte d'essai du début du projet avait
   * gardé son abonnement. Le montant était juste — il additionne les
   * abonnements actifs — mais aucun écran ne permettait de le corriger. Il
   * fallait ouvrir l'administration Django et changer un statut à la main.
   */
  const resiliation = useMutation({
    mutationFn: () =>
      adminApi.resilierAbonnement(organisation.id, { motif: motif.trim() }),
    onSuccess: reussite,
    onError: echec,
  });

  if (!ouvert) {
    return (
      <button
        type="button"
        className="bouton bouton-contour bouton-sm"
        aria-label={`Gérer ${organisation.raison_sociale}`}
        onClick={() => setOuvert(true)}
      >
        Gérer
      </button>
    );
  }

  const active = organisation.statut === "active";
  const motifSaisi = motif.trim().length > 0;

  return (
    <div className="actions-organisation">
      <Champ
        libelle="Motif"
        name={`motif-${organisation.id}`}
        value={motif}
        onChange={(evenement) => setMotif(evenement.target.value)}
        aide="Enregistré au journal de l'organisation."
      />
      <div className="console-gestes">
        <input
          className="champ-saisie"
          type="number"
          min={1}
          max={100}
          aria-label="Nombre de crédits à ajouter"
          style={{ width: "5.5rem" }}
          value={quantite}
          onChange={(evenement) => setQuantite(evenement.target.value)}
        />
        <button
          type="button"
          className="bouton bouton-principal bouton-sm"
          disabled={dotation.isPending || !motifSaisi}
          title={motifSaisi ? undefined : "Le motif est obligatoire."}
          onClick={() => dotation.mutate()}
        >
          Créditer
        </button>
      </div>
      <button
        type="button"
        className="bouton bouton-contour bouton-sm"
        disabled={statut.isPending || (active && !motifSaisi)}
        title={
          active && !motifSaisi
            ? "Indiquez le motif de la suspension."
            : undefined
        }
        onClick={() => statut.mutate(active ? "suspendre" : "reactiver")}
      >
        {active ? "Suspendre" : "Réactiver"}
      </button>
      <button
        type="button"
        className="bouton bouton-contour bouton-sm"
        disabled={marqueParClient.isPending}
        aria-pressed={organisation.marque_par_fiche_client === true}
        title="Masque « Ma marque » dans l'espace : le logo et les couleurs de chaque document viennent de la fiche du client."
        onClick={() => marqueParClient.mutate(!organisation.marque_par_fiche_client)}
      >
        {organisation.marque_par_fiche_client
          ? "Rétablir « Ma marque »"
          : "Marque par fiche client"}
      </button>
      {/* Seulement s'il y a quelque chose à résilier : un bouton qui ne peut
          rien faire invite à cliquer pour découvrir qu'il ne fait rien. */}
      {organisation.formule ? (
        <button
          type="button"
          className="bouton bouton-echec bouton-sm"
          disabled={resiliation.isPending || !motifSaisi}
          title={
            motifSaisi
              ? `Met fin à la formule ${organisation.formule}. Aucun crédit repris.`
              : "Indiquez le motif de la résiliation."
          }
          onClick={() => {
            const somme = (organisation.prix_mensuel_cents / 100).toFixed(2);
            if (
              window.confirm(
                `Résilier l'abonnement ${organisation.formule} de ` +
                  `${organisation.raison_sociale} ?\n\n` +
                  `Le revenu récurrent baissera de ${somme}\u00a0€/mois. ` +
                  `Les ${organisation.solde} crédits déjà au solde sont ` +
                  `conservés : le mois en cours est payé.`,
              )
            ) {
              resiliation.mutate();
            }
          }}
        >
          Résilier l'abonnement
        </button>
      ) : null}
      <button
        type="button"
        className="bouton bouton-discret bouton-sm"
        onClick={() => setOuvert(false)}
      >
        Annuler
      </button>
    </div>
  );
}

export function OrganisationsAdmin() {
  const cache = useQueryClient();
  const [recherche, setRecherche] = useState("");
  const [tri, setTri] = useState<Tri>("consommation");
  const [erreur, setErreur] = useState("");

  const { data, isPending, isError, isRefetchError, error } = useQuery({
    queryKey: ["admin", "organisations"],
    queryFn: adminApi.organisations,
  });

  const toutes = useMemo(() => data?.organisations ?? [], [data]);

  const affichees = useMemo(() => {
    const terme = recherche.trim().toLowerCase();
    const filtrees = terme
      ? toutes.filter(
          (o) =>
            o.raison_sociale.toLowerCase().includes(terme) ||
            o.contact.toLowerCase().includes(terme),
        )
      : [...toutes];
    const comparateurs: Record<
      Tri,
      (a: OrganisationSupervision, b: OrganisationSupervision) => number
    > = {
      nom: (a, b) => a.raison_sociale.localeCompare(b.raison_sociale, "fr"),
      consommation: (a, b) => b.credits_consommes - a.credits_consommes,
      documents: (a, b) => b.documents_produits - a.documents_produits,
      solde: (a, b) => b.solde - a.solde,
    };
    return filtrees.sort(comparateurs[tri]);
  }, [toutes, recherche, tri]);

  const totalRecurrent = toutes
    .filter((o) => o.statut === "active")
    .reduce((somme, o) => somme + o.prix_mensuel_cents, 0);
  const totalSolde = toutes.reduce((somme, o) => somme + o.solde, 0);
  const totalDocuments = toutes.reduce((somme, o) => somme + o.documents_produits, 0);

  return (
    <>
      {isError && (
        <ErreurDeChargement quoi="les organisations" erreur={error} perimees={isRefetchError} />
      )}
      {erreur && <Bandeau ton="echec">{erreur}</Bandeau>}

      {/* Les totaux se calculent sur la liste REÇUE. Sans elle, l'écran
          affichait « 0 organisation », « 0 € » de revenu récurrent et « 0 »
          crédit en circulation : quatre zéros qui se lisent comme une réponse
          (audit du 19/11/2026). */}
      {data && (
        <div className="grille-chiffres">
          <Chiffre
            libelle="Organisations"
            valeur={f.nombre(toutes.length)}
            detail={`${f.nombre(
              toutes.filter((o) => o.statut === "active").length,
            )} actives`}
          />
          <Chiffre
            libelle="Revenu récurrent"
            valeur={f.montant(totalRecurrent)}
            detail="Somme des formules actives"
            accent
          />
          <Chiffre
            libelle="Crédits en circulation"
            valeur={f.nombre(totalSolde)}
            detail="Tous portefeuilles confondus"
          />
          <Chiffre
            libelle="Documents produits"
            valeur={f.nombre(totalDocuments)}
            detail="Depuis l'origine"
          />
        </div>
      )}

      <Carte
        titre={
          data
            ? `${affichees.length} organisation${affichees.length > 1 ? "s" : ""}`
            : "Organisations"
        }
        note="Créditer un compte ou le suspendre se fait directement ici."
        action={
          <div className="console-outils">
            <label className="champ console-recherche">
              <span className="visuellement-cache">Rechercher une organisation</span>
              <Icone nom="recherche" />
              <input
                className="champ-saisie"
                type="search"
                placeholder="Rechercher…"
                value={recherche}
                onChange={(evenement) => setRecherche(evenement.target.value)}
              />
            </label>
            <label className="champ">
              <span className="visuellement-cache">Trier les organisations par</span>
              <select
                className="champ-saisie"
                value={tri}
                onChange={(evenement) => setTri(evenement.target.value as Tri)}
              >
                <option value="consommation">Trier par consommation</option>
                <option value="documents">Trier par documents produits</option>
                <option value="solde">Trier par solde</option>
                <option value="nom">Trier par nom</option>
              </select>
            </label>
          </div>
        }
      >
        {isPending ? (
          <Squelette lignes={5} />
        ) : affichees.length === 0 ? (
          // « Aucune » ne se dit que sur une liste REÇUE et à jour.
          data &&
          !isError && (
            <Vide
              icone={<Icone nom="organisations" />}
              titre={recherche ? "Aucun résultat" : "Aucune organisation"}
              texte={
                recherche
                  ? "Essayez un autre terme."
                  : "Les organisations apparaîtront ici dès la première création."
              }
            />
          )
        ) : (
          <div className="tableau-cadre tableau-defile">
            <table className="tableau">
              <thead>
                <tr>
                  <th scope="col">Organisation</th>
                  <th scope="col">Formule</th>
                  <th scope="col">État</th>
                  <th scope="col" className="nombre">
                    Solde
                  </th>
                  <th scope="col" className="nombre">
                    Crédits consommés
                  </th>
                  <th scope="col" className="nombre">
                    Documents
                  </th>
                  <th scope="col" className="nombre">
                    Équipe
                  </th>
                  <th scope="col">
                    <span className="visuellement-cache">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {affichees.map((organisation) => (
                  <tr key={organisation.id}>
                    <td>
                      <strong>{organisation.raison_sociale}</strong>
                      <div className="carte-note">{organisation.contact}</div>
                    </td>
                    <td>
                      {organisation.formule || "—"}
                      {organisation.prix_mensuel_cents > 0 && (
                        <div className="carte-note">
                          {f.montant(organisation.prix_mensuel_cents)} / mois ·{" "}
                          {f.nombre(organisation.credits_par_echeance)} crédits
                        </div>
                      )}
                    </td>
                    <td>
                      <Pastille statut={organisation.statut} />
                    </td>
                    <td className="nombre">{f.nombre(organisation.solde)}</td>
                    <td className="nombre">
                      {f.nombre(organisation.credits_consommes)}
                    </td>
                    <td className="nombre">
                      {f.nombre(organisation.documents_produits)}
                    </td>
                    <td className="nombre">
                      {f.nombre(organisation.membres)}
                      <div className="carte-note">
                        {f.nombre(organisation.clients_finaux)} client
                        {organisation.clients_finaux > 1 ? "s" : ""}
                      </div>
                    </td>
                    <td>
                      <ActionsOrganisation
                        organisation={organisation}
                        onErreur={setErreur}
                        onFait={() => {
                          setErreur("");
                          void cache.invalidateQueries({ queryKey: ["admin"] });
                        }}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Carte>

      <p className="carte-note">
        Chaque dotation est enregistrée au journal de l'organisation avec son
        motif. Une suspension empêche toute nouvelle commande ; les documents
        déjà produits restent accessibles au client.
      </p>
    </>
  );
}
