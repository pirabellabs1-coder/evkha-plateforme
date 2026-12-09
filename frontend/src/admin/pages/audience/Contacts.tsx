/** Les contacts de l'audience, présentés comme ceux de Systeme.io
 * (demande de la gérante, décembre 2026) :
 *
 * - à gauche, « Filtrer par » : chaque critère se coche, puis se règle ;
 * - au centre, « Contacts N » et la liste : case, contact, ajouté le, tags ;
 * - une barre d'actions apparaît dès qu'une ligne est cochée : ajouter ou
 *   supprimer un tag, désinscrire, effacer ;
 * - en bas, « Résultats par page » et les flèches.
 *
 * Rien n'est inventé côté serveur : chaque geste passe par une route qui
 * existait (`dashboard.audience`, `dashboard.lettre.ajouter_des_abonnes`).
 * Effacer reste l'effacement RGPD (opposition gardée), toujours confirmé. */
import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { adminApi, type ContactDeLAudience, type TagDeLAudience } from "../../api";
import { Fenetre } from "../../Fenetre";
import { Icone } from "../../icones";
import * as f from "../../../espace/format";
import { Bandeau, ErreurDeChargement, Squelette, Vide } from "../../../espace/composants/Interface";
import { AjoutDAbonnes } from "../Lettre";
import { CLE_TAGS } from "../lettre/outils";
import { MenuDeroulant } from "../../MenuDeroulant";
import { TagsDuContact } from "./Tags";

export interface FiltreDeTag {
  mode: "avec" | "sans";
  tag: string;
}

interface Filtres {
  email?: string;
  tag?: FiltreDeTag;
  ajouteDu?: string;
  ajouteAu?: string;
  ajoute?: boolean;
  lettre?: "inscrit" | "non" | "desinscrit";
  provenance?: string;
}

const PAR_PAGE = [10, 20, 50, 100];

function message(cause: unknown, repli: string): string {
  return cause instanceof Error && cause.message ? cause.message : repli;
}

function enregistrerLeFichier(blob: Blob, nom: string): void {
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

function garde(contact: ContactDeLAudience, filtres: Filtres): boolean {
  if (filtres.email !== undefined && !contact.email.toLowerCase().includes(filtres.email.trim().toLowerCase())) {
    return false;
  }
  if (filtres.tag?.tag) {
    const porte = contact.tags.some((t) => t.id === filtres.tag?.tag);
    if (filtres.tag.mode === "avec" ? !porte : porte) return false;
  }
  if (filtres.ajoute) {
    // Le jour à l'heure de Paris, celui que la colonne affiche.
    const jour = new Date(contact.premiere_demande_le).toLocaleDateString("sv-SE", { timeZone: "Europe/Paris" });
    if (filtres.ajouteDu && jour < filtres.ajouteDu) return false;
    if (filtres.ajouteAu && jour > filtres.ajouteAu) return false;
  }
  if (filtres.lettre === "inscrit" && !contact.inscrit_a_la_lettre) return false;
  if (filtres.lettre === "non" && contact.inscrit_a_la_lettre) return false;
  if (filtres.lettre === "desinscrit" && !contact.desinscrit_le) return false;
  if (filtres.provenance && !contact.demandes.includes(filtres.provenance)) return false;
  return true;
}

/** La ligne sous l'adresse : d'où elle vient, et où elle en est de la lettre. */
function etatDeLaLettre(contact: ContactDeLAudience): string {
  if (contact.rebond_le) return `En rebond depuis le ${f.dateCourte(contact.rebond_le)} : plus rien ne lui part`;
  if (contact.inscrit_a_la_lettre) return `Abonnée à la newsletter depuis le ${f.dateCourte(contact.lettre_le)}`;
  if (contact.desinscrit_le) return `Désinscrite le ${f.dateCourte(contact.desinscrit_le)}`;
  return "Non abonnée à la newsletter";
}

function toutCocheDe(lignes: ContactDeLAudience[], choisis: Set<string>): boolean {
  return lignes.length > 0 && lignes.every((c) => choisis.has(c.id));
}

// ── Le panneau « Filtrer par » ──────────────────────────────────────────────

function Critere({
  libelle,
  icone,
  actif,
  basculer,
  children,
}: {
  libelle: string;
  icone: string;
  actif: boolean;
  basculer: (actif: boolean) => void;
  children?: React.ReactNode;
}) {
  return (
    <div className="aud-critere">
      <label className="aud-critere-ligne">
        <span className="aud-critere-icone" aria-hidden="true">
          {icone}
        </span>
        <span className="aud-critere-libelle">{libelle}</span>
        <input type="checkbox" checked={actif} onChange={(e) => basculer(e.target.checked)} />
      </label>
      {actif && <div className="aud-critere-reglage">{children}</div>}
    </div>
  );
}

function PanneauDeFiltres({
  filtres,
  changer,
  tags,
  provenances,
}: {
  filtres: Filtres;
  changer: (f: Filtres) => void;
  tags: TagDeLAudience[];
  provenances: string[];
}) {
  const nombre = Object.entries(filtres).filter(
    ([k, v]) => v !== undefined && k !== "ajouteDu" && k !== "ajouteAu",
  ).length;
  return (
    <aside className="aud-panneau" aria-label="Filtrer les contacts">
      <p className="aud-panneau-titre">Filtrer par</p>
      <div className="aud-panneau-corps">
        <p className="aud-panneau-section">Coordonnées</p>
        <Critere
          libelle="Email"
          icone="✉"
          actif={filtres.email !== undefined}
          basculer={(a) => changer({ ...filtres, email: a ? "" : undefined })}
        >
          <input
            className="champ-saisie"
            type="search"
            aria-label="L'adresse contient"
            placeholder="contient…"
            value={filtres.email ?? ""}
            onChange={(e) => changer({ ...filtres, email: e.target.value })}
            autoComplete="off"
          />
        </Critere>

        <p className="aud-panneau-section">Champs système</p>
        <Critere
          libelle="Tag"
          icone="#"
          actif={filtres.tag !== undefined}
          basculer={(a) => changer({ ...filtres, tag: a ? { mode: "avec", tag: "" } : undefined })}
        >
          <select
            className="champ-saisie"
            aria-label="Condition du tag"
            value={filtres.tag?.mode ?? "avec"}
            onChange={(e) =>
              changer({ ...filtres, tag: { tag: filtres.tag?.tag ?? "", mode: e.target.value as "avec" | "sans" } })
            }
          >
            <option value="avec">Contact marqué avec</option>
            <option value="sans">Contact non marqué avec</option>
          </select>
          <select
            className="champ-saisie"
            aria-label="Tag"
            value={filtres.tag?.tag ?? ""}
            onChange={(e) => changer({ ...filtres, tag: { mode: filtres.tag?.mode ?? "avec", tag: e.target.value } })}
          >
            <option value="">Choisir un tag</option>
            {tags.map((t) => (
              <option key={t.id} value={t.id}>
                {t.nom}
              </option>
            ))}
          </select>
        </Critere>
        <Critere
          libelle="Date d'ajout"
          icone="◷"
          actif={filtres.ajoute === true}
          basculer={(a) =>
            changer(a ? { ...filtres, ajoute: true } : { ...filtres, ajoute: undefined, ajouteDu: undefined, ajouteAu: undefined })
          }
        >
          <label className="aud-date-champ">
            <span>Du</span>
            <input
              className="champ-saisie"
              type="date"
              value={filtres.ajouteDu ?? ""}
              onChange={(e) => changer({ ...filtres, ajouteDu: e.target.value || undefined })}
            />
          </label>
          <label className="aud-date-champ">
            <span>Au</span>
            <input
              className="champ-saisie"
              type="date"
              value={filtres.ajouteAu ?? ""}
              onChange={(e) => changer({ ...filtres, ajouteAu: e.target.value || undefined })}
            />
          </label>
        </Critere>
        <Critere
          libelle="Newsletter"
          icone="✦"
          actif={filtres.lettre !== undefined}
          basculer={(a) => changer({ ...filtres, lettre: a ? "inscrit" : undefined })}
        >
          <select
            className="champ-saisie"
            aria-label="État de la newsletter"
            value={filtres.lettre ?? "inscrit"}
            onChange={(e) => changer({ ...filtres, lettre: e.target.value as Filtres["lettre"] })}
          >
            <option value="inscrit">Abonnés</option>
            <option value="non">Non abonnés</option>
            <option value="desinscrit">Désinscrits</option>
          </select>
        </Critere>
        {provenances.length > 0 && (
          <Critere
            libelle="Provenance"
            icone="↘"
            actif={filtres.provenance !== undefined}
            basculer={(a) => changer({ ...filtres, provenance: a ? provenances[0] : undefined })}
          >
            <select
              className="champ-saisie"
              aria-label="Provenance"
              value={filtres.provenance ?? ""}
              onChange={(e) => changer({ ...filtres, provenance: e.target.value })}
            >
              {provenances.map((p) => (
                <option key={p} value={p}>
                  {p}
                </option>
              ))}
            </select>
          </Critere>
        )}
      </div>
      <div className="aud-panneau-pied">
        <button
          type="button"
          className="bouton bouton-discret bouton-sm"
          disabled={nombre === 0}
          onClick={() => changer({})}
        >
          Tout effacer
        </button>
      </div>
    </aside>
  );
}

// ── La fenêtre « Ajouter un tag » / « Supprimer un tag » d'une sélection ────

function FenetreDeTag({
  retirer,
  adresses,
  tags,
  fermer,
  surSucces,
}: {
  retirer: boolean;
  adresses: string[];
  tags: TagDeLAudience[];
  fermer: () => void;
  surSucces: (texte: string) => void;
}) {
  const [choix, setTag] = useState("");
  // Dérivé : la fenêtre peut s'ouvrir avant que les tags soient lus.
  const tag = choix || tags[0]?.id || "";
  const [erreur, setErreur] = useState("");
  const pose = useMutation({
    mutationFn: () => adminApi.poserUnTagParListe(tag, adresses.join("\n"), retirer),
    onSuccess: (r) => {
      const nom = tags.find((t) => t.id === tag)?.nom ?? "";
      surSucces(
        `Tag « ${nom} » ${retirer ? "retiré de" : "ajouté à"} ${f.nombre(r.contacts)} contact${r.contacts > 1 ? "s" : ""}.`,
      );
      fermer();
    },
    onError: (c) => setErreur(message(c, "Le tag n'a pas été modifié.")),
  });
  const n = adresses.length;
  return (
    <Fenetre titre={retirer ? "Supprimer un tag" : "Ajouter un tag"} onFermer={fermer} verrouillee={pose.isPending}>
      {erreur && <Bandeau ton="echec">{erreur}</Bandeau>}
      {tags.length === 0 ? (
        <p className="carte-note">Aucun tag pour l'instant : créez-en un dans l'onglet Tags.</p>
      ) : (
        <label className="champ">
          <span className="champ-libelle">Tag</span>
          <select className="champ-saisie" value={tag} onChange={(e) => setTag(e.target.value)}>
            {tags.map((t) => (
              <option key={t.id} value={t.id}>
                {t.nom}
              </option>
            ))}
          </select>
        </label>
      )}
      <p className="carte-note">
        {retirer ? "Retiré de" : "Ajouté à"} {f.nombre(n)} contact{n > 1 ? "s" : ""} sélectionné{n > 1 ? "s" : ""}.
      </p>
      <div className="console-fenetre-pied">
        <button type="button" className="bouton bouton-contour" onClick={fermer} disabled={pose.isPending}>
          Annuler
        </button>
        <button
          type="button"
          className="bouton bouton-principal"
          disabled={!tag || pose.isPending}
          onClick={() => pose.mutate()}
        >
          {retirer ? "Supprimer le tag" : "Ajouter le tag"}
        </button>
      </div>
    </Fenetre>
  );
}

// ── L'onglet ────────────────────────────────────────────────────────────────

export function ListeDesContacts({
  filtreInitial,
}: {
  /** Venu de l'onglet Tags (« Voir les contacts »). */
  filtreInitial?: FiltreDeTag;
}) {
  const cache = useQueryClient();
  const [filtres, setFiltres] = useState<Filtres>(filtreInitial ? { tag: filtreInitial } : {});
  const [page, setPage] = useState(0);
  const [parPage, setParPage] = useState(10);
  const [choisis, setChoisis] = useState<Set<string>>(new Set());
  const [annonce, setAnnonce] = useState("");
  const [ajoutEnCours, setAjoutEnCours] = useState(false);
  const [erreurDeTags, setErreurDeTags] = useState("");
  const [erreur, setErreur] = useState("");
  const [fenetre, setFenetre] = useState<
    | { type: "ajout"; seul: boolean }
    | { type: "tag"; retirer: boolean }
    | { type: "tags-du-contact"; contact: ContactDeLAudience }
    | null
  >(null);

  const lecture = useQuery({ queryKey: ["admin", "audience"], queryFn: adminApi.audience });
  const tags = useQuery({ queryKey: CLE_TAGS, queryFn: adminApi.tagsDeLAudience });

  const dire = (texte: string) => {
    setErreur("");
    setAnnonce(texte);
  };
  const echouer = (texte: string) => {
    setAnnonce("");
    setErreur(texte);
  };
  const relire = () => {
    void cache.invalidateQueries({ queryKey: ["admin", "audience"] });
    void cache.invalidateQueries({ queryKey: ["admin", "lettre"] });
  };

  const exportation = useMutation({
    networkMode: "always",
    mutationFn: (lettre: boolean) => adminApi.exporterLAudience(lettre),
    onSuccess: (fichier) => {
      enregistrerLeFichier(fichier.blob, fichier.nom);
      dire(`Le fichier « ${fichier.nom} » est prêt : votre navigateur l'enregistre dans vos téléchargements.`);
    },
    onError: (c) => echouer(message(c, "Le fichier n'a pas pu être préparé. Réessayez.")),
  });

  /** Désinscrire ou effacer, un ou plusieurs contacts, l'un après l'autre. */
  const geste = useMutation({
    mutationFn: async ({ action, cibles }: { action: "desinscrire" | "effacer"; cibles: ContactDeLAudience[] }) => {
      let faits = 0;
      for (const c of cibles) {
        try {
          if (action === "desinscrire") await adminApi.desinscrireDeLaLettre(c.id);
          else await adminApi.effacerUnContact(c.id);
        } catch (cause) {
          // Un lot arrêté en route le dit : les premiers SONT partis.
          if (faits === 0) throw cause;
          const verbe = action === "desinscrire" ? "désinscrits" : "effacés";
          throw new Error(
            `${f.nombre(faits)} contact${faits > 1 ? "s" : ""} sur ${f.nombre(cibles.length)} ${verbe} ; ${c.email} n'a pas pu l'être (${message(cause, "erreur inconnue")}).`,
            { cause },
          );
        }
        faits += 1;
      }
    },
    onSuccess: (_, { action, cibles }) => {
      const qui = cibles.length === 1 ? cibles[0].email : `${f.nombre(cibles.length)} contacts`;
      dire(
        action === "desinscrire"
          ? `${qui} ne recevr${cibles.length === 1 ? "a" : "ont"} plus la newsletter.`
          : cibles.length === 1
            ? `${qui} est effacée, avec son historique.`
            : `${qui} effacés, avec leur historique.`,
      );
      setChoisis(new Set());
      relire();
    },
    onError: (c, { action }) => {
      echouer(message(c, action === "desinscrire" ? "La désinscription n'a pas abouti. Réessayez." : "L'effacement n'a pas abouti. Réessayez."));
      setChoisis(new Set());
      relire();
    },
  });

  function desinscrire(cibles: ContactDeLAudience[]) {
    const inscrits = cibles.filter((c) => c.inscrit_a_la_lettre);
    if (inscrits.length === 0) return;
    const qui = inscrits.length === 1 ? inscrits[0].email : `${f.nombre(inscrits.length)} contacts`;
    if (window.confirm(`Retirer ${qui} de la newsletter ? L'historique reste visible.`)) {
      geste.mutate({ action: "desinscrire", cibles: inscrits });
    }
  }
  function effacer(cibles: ContactDeLAudience[]) {
    const qui = cibles.length === 1 ? cibles[0].email : `${f.nombre(cibles.length)} contacts`;
    if (
      window.confirm(
        cibles.length === 1
          ? `Effacer définitivement ${qui} et tout son historique ? À faire seulement si la personne le demande. Cette action est irréversible.`
          : `Effacer définitivement ${qui} (${cibles
              .slice(0, 3)
              .map((c) => c.email)
              .join(", ")}${cibles.length > 3 ? "…" : ""}) et tout leur historique ? À faire seulement si ces personnes le demandent. Cette action est irréversible.`,
      )
    ) {
      geste.mutate({ action: "effacer", cibles });
    }
  }

  const tous = useMemo(() => lecture.data?.contacts ?? [], [lecture.data]);
  const provenances = useMemo(
    () => Array.from(new Set(tous.flatMap((c) => c.demandes))).sort((a, b) => a.localeCompare(b, "fr")),
    [tous],
  );
  const visibles = useMemo(() => tous.filter((c) => garde(c, filtres)), [tous, filtres]);
  const pages = Math.max(1, Math.ceil(visibles.length / parPage));
  const pageSure = Math.min(page, pages - 1);
  const affiches = visibles.slice(pageSure * parPage, pageSure * parPage + parPage);
  // La sélection, c'est ce qui est COCHÉ ET À L'ÉCRAN : une ligne sortie du
  // filtre ou de la page n'est jamais effacée sans qu'on la voie.
  const selection = affiches.filter((c) => choisis.has(c.id));
  const enPartie = !toutCocheDe(affiches, choisis) && affiches.some((c) => choisis.has(c.id));
  const toutCoche = toutCocheDe(affiches, choisis);

  function changerFiltres(suivants: Filtres) {
    setFiltres(suivants);
    setPage(0);
    // Une sélection ne survit pas au filtre : « Supprimer » n'agit jamais
    // sur une ligne qu'on ne voit plus.
    setChoisis(new Set());
  }
  function cocher(id: string, oui: boolean) {
    setChoisis((avant) => {
      const apres = new Set(avant);
      if (oui) apres.add(id);
      else apres.delete(id);
      return apres;
    });
  }

  const data = lecture.data;
  return (
    <div className={selection.length > 0 ? "aud-disposition aud-avec-barre" : "aud-disposition"}>
      <PanneauDeFiltres
        filtres={filtres}
        changer={changerFiltres}
        tags={tags.data?.tags ?? []}
        provenances={provenances}
      />

      <section className="aud-principal" aria-label="Contacts">
        <div className="aud-entete">
          <h2 className="aud-titre">
            Contacts <span className="aud-compte">{f.nombre(visibles.length)}</span>
          </h2>
          <div className="aud-entete-actions">
            <MenuDeroulant
              bouton={
                <>
                  <Icone nom="telecharger" taille={16} /> Exporter <Icone nom="deplier" taille={14} />
                </>
              }
              actions={[
                {
                  libelle: "Inscrits à la newsletter",
                  surClic: () => exportation.mutate(true),
                  desactive: exportation.isPending || !data || data.inscrits_a_la_lettre === 0,
                },
                {
                  libelle: "Toutes les adresses",
                  surClic: () => exportation.mutate(false),
                  desactive: exportation.isPending || !data || data.total === 0,
                },
              ]}
            />
            <MenuDeroulant
              classeBouton="bouton bouton-principal bouton-sm"
              bouton={
                <>
                  Ajouter des contacts <Icone nom="deplier" taille={14} />
                </>
              }
              actions={[
                { libelle: "Ajouter un contact", surClic: () => setFenetre({ type: "ajout", seul: true }) },
                { libelle: "Importer des contacts", surClic: () => setFenetre({ type: "ajout", seul: false }) },
              ]}
            />
          </div>
        </div>

        {lecture.isError && (
          <ErreurDeChargement quoi="l'audience" erreur={lecture.error} perimees={lecture.isRefetchError} />
        )}
        {erreur && <Bandeau ton="echec">{erreur}</Bandeau>}
        {annonce && <Bandeau ton="succes">{annonce}</Bandeau>}

        <div className="aud-tableau">
          {lecture.isPending ? (
            <Squelette lignes={5} />
          ) : visibles.length === 0 ? (
            data &&
            !lecture.isError && (
              <Vide
                icone={<Icone nom="audience" />}
                titre={tous.length > 0 ? "Aucun contact ne correspond" : "Aucun contact pour l'instant"}
                texte="Les personnes qui téléchargent une ressource gratuite ou s'abonnent à la newsletter apparaîtront ici."
              />
            )
          ) : (
            <table className="tableau aud-table">
              <thead>
                <tr>
                  <th scope="col" className="aud-col-case">
                    <input
                      type="checkbox"
                      aria-label="Sélectionner les contacts de cette page"
                      ref={(el) => {
                        if (el) el.indeterminate = enPartie;
                      }}
                      checked={toutCoche}
                      onChange={(e) => affiches.forEach((c) => cocher(c.id, e.target.checked))}
                    />
                  </th>
                  <th scope="col">Contacts</th>
                  <th scope="col">Ajouté le</th>
                  <th scope="col">Tags</th>
                  <th scope="col" className="aud-col-actions">
                    <span className="visuellement-cache">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {affiches.map((contact) => (
                  <tr key={contact.id} className={choisis.has(contact.id) ? "aud-ligne-choisie" : undefined}>
                    <td className="aud-col-case">
                      <input
                        type="checkbox"
                        aria-label={`Sélectionner ${contact.email}`}
                        checked={choisis.has(contact.id)}
                        onChange={(e) => cocher(contact.id, e.target.checked)}
                      />
                    </td>
                    <td>
                      <div className="aud-contact">
                        <span className="aud-avatar" aria-hidden="true">
                          {contact.email.charAt(0).toUpperCase()}
                        </span>
                        <span className="aud-contact-texte">
                          <strong className="aud-email">{contact.email}</strong>
                          <span className="aud-sous-ligne">
                            {contact.demandes.join(", ")}
                            {contact.demandes.length > 0 && " · "}
                            {etatDeLaLettre(contact)}
                          </span>
                        </span>
                      </div>
                    </td>
                    <td className="console-tabulaire aud-date">{f.dateHeure(contact.premiere_demande_le)}</td>
                    <td>
                      <div className="aud-pastilles">
                        {contact.tags.map((t) => (
                          <span key={t.id} className="aud-pastille">
                            {t.nom}
                          </span>
                        ))}
                      </div>
                    </td>
                    <td className="aud-col-actions">
                      <MenuDeroulant
                        classeBouton="aud-trois-points"
                        etiquette={`Actions pour ${contact.email}`}
                        bouton={<span aria-hidden="true">•••</span>}
                        actions={[
                          {
                            libelle: "Modifier les tags",
                            surClic: () => setFenetre({ type: "tags-du-contact", contact }),
                          },
                          ...(contact.inscrit_a_la_lettre
                            ? [
                                {
                                  libelle: "Désinscrire",
                                  etiquette: `Désinscrire ${contact.email} de la newsletter`,
                                  surClic: () => desinscrire([contact]),
                                  desactive: geste.isPending,
                                },
                              ]
                            : []),
                          {
                            libelle: "Effacer",
                            etiquette: `Effacer ${contact.email} et son historique`,
                            danger: true,
                            surClic: () => effacer([contact]),
                            desactive: geste.isPending,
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

        {visibles.length > 0 && (
          <div className="aud-pagination">
            <label className="aud-par-page">
              <span>Résultats par page</span>
              <select
                className="champ-saisie"
                value={parPage}
                onChange={(e) => {
                  setParPage(Number(e.target.value));
                  setPage(0);
                  setChoisis(new Set());
                }}
              >
                {PAR_PAGE.map((n) => (
                  <option key={n} value={n}>
                    {n}
                  </option>
                ))}
              </select>
            </label>
            <span className="aud-plage" aria-live="polite">
              {f.nombre(pageSure * parPage + 1)}–{f.nombre(Math.min(visibles.length, (pageSure + 1) * parPage))} sur{" "}
              {f.nombre(visibles.length)}
            </span>
            <button
              type="button"
              className="aud-fleche"
              aria-label="Page précédente"
              disabled={pageSure === 0}
              onClick={() => {
                setPage(pageSure - 1);
                setChoisis(new Set());
              }}
            >
              ‹
            </button>
            <button
              type="button"
              className="aud-fleche"
              aria-label="Page suivante"
              disabled={pageSure >= pages - 1}
              onClick={() => {
                setPage(pageSure + 1);
                setChoisis(new Set());
              }}
            >
              ›
            </button>
          </div>
        )}
      </section>

      {selection.length > 0 && (
        <div className="aud-barre" role="toolbar" aria-label="Actions sur la sélection">
          <button
            type="button"
            className="aud-barre-fermer"
            aria-label="Vider la sélection"
            onClick={() => setChoisis(new Set())}
          >
            <Icone nom="fermer" taille={16} />
          </button>
          <span className="aud-barre-compte">
            <Icone nom="coche" taille={14} /> {f.nombre(selection.length)} contact{selection.length > 1 ? "s" : ""}{" "}
            sélectionné{selection.length > 1 ? "s" : ""}
          </span>
          <button
            type="button"
            className="aud-barre-action"
            onClick={() => setFenetre({ type: "tag", retirer: false })}
          >
            Ajouter un tag
          </button>
          <button
            type="button"
            className="aud-barre-action"
            onClick={() => setFenetre({ type: "tag", retirer: true })}
          >
            Supprimer un tag
          </button>
          <MenuDeroulant
            classeBouton="aud-barre-action"
            aDroite={false}
            bouton={<>••• Plus</>}
            actions={[
              {
                libelle: "Désinscrire de la newsletter",
                surClic: () => desinscrire(selection),
                desactive: geste.isPending || !selection.some((c) => c.inscrit_a_la_lettre),
              },
            ]}
          />
          <button
            type="button"
            className="bouton bouton-echec bouton-sm"
            disabled={geste.isPending}
            onClick={() => effacer(selection)}
          >
            Supprimer
          </button>
        </div>
      )}

      {fenetre?.type === "ajout" && (
        <Fenetre
          titre={fenetre.seul ? "Ajouter un contact" : "Importer des contacts"}
          onFermer={() => setFenetre(null)}
          verrouillee={ajoutEnCours}
        >
          <AjoutDAbonnes seul={fenetre.seul} sansCadre surEnvoi={setAjoutEnCours} />
          <div className="console-fenetre-pied">
            <button
              type="button"
              className="bouton bouton-contour"
              disabled={ajoutEnCours}
              onClick={() => setFenetre(null)}
            >
              Fermer
            </button>
          </div>
        </Fenetre>
      )}
      {fenetre?.type === "tag" && (
        <FenetreDeTag
          retirer={fenetre.retirer}
          adresses={selection.map((c) => c.email)}
          tags={tags.data?.tags ?? []}
          fermer={() => setFenetre(null)}
          surSucces={(texte) => {
            dire(texte);
            setChoisis(new Set());
            relire();
          }}
        />
      )}
      {fenetre?.type === "tags-du-contact" && (
        <Fenetre
          titre={`Tags de ${fenetre.contact.email}`}
          onFermer={() => {
            setErreurDeTags("");
            setFenetre(null);
          }}
        >
          {erreurDeTags && <Bandeau ton="echec">{erreurDeTags}</Bandeau>}
          <TagsDuContact
            contact={tous.find((c) => c.id === fenetre.contact.id) ?? fenetre.contact}
            surErreur={setErreurDeTags}
          />
          <div className="console-fenetre-pied">
            <button
              type="button"
              className="bouton bouton-principal"
              onClick={() => {
                setErreurDeTags("");
                setFenetre(null);
              }}
            >
              Terminé
            </button>
          </div>
        </Fenetre>
      )}
    </div>
  );
}
