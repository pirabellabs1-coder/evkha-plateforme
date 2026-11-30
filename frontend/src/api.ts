/** Client d'API vers le backend Django (dashboard endpoints). */

import { clearToken, getToken } from "./auth";

const BASE = import.meta.env.VITE_API_URL ?? "";

async function get<T>(path: string, params?: Record<string, string>): Promise<T> {
  const url = new URL(`${BASE}/api/dashboard${path}`, window.location.origin);
  if (params) {
    Object.entries(params).forEach(([k, v]) => url.searchParams.set(k, v));
  }
  const token = getToken();
  const res = await fetch(url.toString(), {
    headers: {
      Accept: "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    credentials: "include",
  });
  if (res.status === 401) {
    clearToken();
    window.location.href = "/login";
    throw new Error("Unauthorized");
  }
  if (!res.ok) {
    const body = await res.text();
    throw new Error(`API ${path} → ${res.status}: ${body}`);
  }
  return res.json() as Promise<T>;
}

/** Télécharge un fichier servi par le tableau de bord, jeton compris.
 *  Un simple lien ne porterait pas l'en-tête d'authentification. */
async function telechargerFichier(path: string, nomDeRepli: string): Promise<void> {
  const url = new URL(`${BASE}/api/dashboard${path}`, window.location.origin);
  const token = getToken();
  const res = await fetch(url.toString(), {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    credentials: "include",
  });
  if (res.status === 401) {
    clearToken();
    window.location.href = "/login";
    throw new Error("Unauthorized");
  }
  if (!res.ok) throw new Error(`Téléchargement impossible (${res.status}).`);
  const disposition = res.headers.get("Content-Disposition") ?? "";
  const nom = /filename="([^"]+)"/.exec(disposition)?.[1] ?? nomDeRepli;
  const lien = document.createElement("a");
  lien.href = URL.createObjectURL(await res.blob());
  lien.download = nom;
  document.body.appendChild(lien);
  lien.click();
  lien.remove();
  URL.revokeObjectURL(lien.href);
}

async function post<T>(path: string, body: unknown): Promise<T> {
  const url = new URL(`${BASE}/api/dashboard${path}`, window.location.origin);
  const token = getToken();
  const res = await fetch(url.toString(), {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    credentials: "include",
    body: JSON.stringify(body),
  });
  if (res.status === 401) {
    clearToken();
    window.location.href = "/login";
    throw new Error("Unauthorized");
  }
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    throw new Error((data as { error?: string }).error ?? `Erreur ${res.status}`);
  }
  return res.json() as Promise<T>;
}

// --- Types -------------------------------------------------------------------

export interface OverviewData {
  jobs: {
    total: number;
    today: number;
    running: number;
    failed: number;
  };
  cost_30d_eur: string;
  incidents: {
    open: number;
    critical_or_high: number;
  };
  customers: { total: number };
  subscriptions: { active: number };
  orders: { waiting_intake: number };
}

export interface JobSummary {
  id: string;
  deliverable_type: string;
  status: string;
  /**
   * Le dossier se dit « en cours » alors que plus personne ne travaille dessus.
   *
   * Calculé par le backend, jamais déduit ici : la règle (aucun chapitre touché
   * depuis vingt minutes) vit dans `generation.services`. La redécider en
   * TypeScript ferait deux sources pour la même vérité — et c'est exactement ce
   * qui s'était produit sur le bouton « Relancer », dont la condition front
   * `failed || cancelled` était plus stricte que le backend. Il était donc
   * caché précisément dans le cas qui l'a fait écrire.
   */
  interrompue: boolean;
  /** Minutes écoulées depuis le dernier chapitre touché. `null` hors « en cours ». */
  minutes_sans_progression: number | null;
  /**
   * Verdict du gate qualité : `pending`, `running`, `passed`, `failed`, `blocked`.
   *
   * `blocked` veut dire que le document n'est PAS parti automatiquement. La
   * livraison reste possible à la main — c'est une dérogation prévue, « décision
   * humaine assumée » selon `generation/gate.py`. Encore faut-il que l'humain
   * la voie : le backend sérialisait ce champ depuis toujours et AUCUN écran ne
   * le lisait. Trois dossiers bloqués sont partis chez la cliente le
   * 10/08/2026, étude de marché comprise, avec le même bouton et aucun
   * avertissement. On n'assume pas une décision qu'on ne voit pas.
   */
  qa_status: string;
  total_cost_eur: string;
  budget_eur: string;
  chapters_done: number;
  chapters_total: number;
  started_at: string | null;
  completed_at: string | null;
  order_id: string;
  error_message: string | null;
  pdf_download_url: string | null;
  delivery_status: string | null;
}

/**
 * Une livraison RETENUE : le gate a refusé, et le document n'est pas parti.
 *
 * ## Pourquoi la livraison entre dans la condition
 *
 * Un dossier déjà envoyé n'est plus « bloqué » : la décision est prise, le
 * client a son document. Continuer à l'afficher en rouge, c'est alarmer sur
 * une chose qu'aucun geste ne peut changer — et c'était contradictoire à
 * lire : « Qualité : bloqué » à côté de « ✓ Email envoyé ».
 *
 * L'avertissement ne vaut que là où il est ACTIONNABLE : avant l'envoi, quand
 * on peut encore relire, recontrôler ou renoncer. C'est aussi ce qui lui rend
 * son sens — un badge qui crie sur des dossiers réglés finit ignoré, et le
 * jour où il dit vrai personne ne le regarde.
 *
 * La règle vit ici et nulle part ailleurs, pour la raison qui a déjà piégé le
 * bouton « Relancer » : deux conditions écrites à deux endroits finissent par
 * diverger, et celle du front était plus stricte que celle du back exactement
 * dans le cas qu'elle devait couvrir.
 */
export function livraisonBloquee(
  job: Pick<JobSummary, "qa_status" | "delivery_status">,
): boolean {
  return job.qa_status === "blocked" && job.delivery_status !== "sent";
}

/**
 * Un dossier relançable : échoué, annulé, interrompu — ou TERMINÉ avec un trou.
 *
 * Le dernier cas est arrivé après les autres. Un chapitre qui coince ne tue
 * plus l'étude : le dossier se termine avec un trou nommé, ce qui vaut mieux
 * que de perdre vingt-deux chapitres corrects. Mais sans ce bouton, le trou
 * devenait DÉFINITIF — stratégie `0f9fb13a` (11/08/2026), chapitre 0 perdu
 * sur un encadré d'une ligne de trop, vingt chapitres livrés, rien à faire.
 *
 * La relance ne réécrit que les chapitres en échec : la dépense se limite au
 * trou.
 *
 * ## « Intervention requise » avec un chapitre en échec : le même trou
 *
 * Le serveur l'accepte depuis le business plan `db3aa88d` (16/11/2026) :
 * chapitre 5 mort sur une erreur de format, vingt et un chapitres écrits, et
 * un dossier passé de `done` à `intervention_requise` à l'assemblage
 * (`job_relaunch`, `backend/dashboard/views.py`). L'écran, lui, n'avait rien
 * appris : ni libellé, ni filtre, ni bouton. Le correctif était en ligne et le
 * seul moyen de s'en servir restait une requête écrite à la main — une fois
 * de plus, sur ce même bouton, la règle du front était plus stricte que celle
 * du serveur (audit du 19/11/2026).
 *
 * Les deux statuts ne se lisent pas tout à fait de la même façon, parce que
 * le serveur ne les traite pas de la même façon :
 *
 * - `done` : il FERME d'abord les chapitres restés en attente ou en cours
 *   (`fermer_les_chapitres_inacheves`), puis cherche un échec. « Incomplet »
 *   suffit donc ;
 * - `intervention_requise` : il ne ferme rien et exige un chapitre en ÉCHEC.
 *   La fiche connaît ses chapitres et répond exactement. La liste n'a que le
 *   compte : « incomplet » y est le meilleur signe disponible, et le serveur
 *   tranche — son refus s'affiche sous le bouton, en toutes lettres.
 *
 * Un dossier `intervention_requise` COMPLET n'est pas relançable : il a été
 * retenu au contrôle, aucun chapitre n'est à refaire.
 */
export function estRelancable(
  job: Pick<JobSummary, "status" | "interrompue" | "chapters_done" | "chapters_total"> & {
    /** Présents sur la fiche (`JobDetail`), absents de la liste. */
    chapters?: Pick<Chapter, "status">[];
  },
): boolean {
  const incomplet = job.chapters_done < job.chapters_total;
  const unChapitreEnEchec = job.chapters
    ? job.chapters.some((chapitre) => chapitre.status === "failed")
    : incomplet;
  const trouAcombler =
    (job.status === "done" && incomplet) ||
    (job.status === "intervention_requise" && unChapitreEnEchec);
  return (
    job.status === "failed" ||
    job.status === "cancelled" ||
    job.interrompue ||
    trouAcombler
  );
}

/** La relecture finale tourne-t-elle encore sur ce dossier ?
 *
 * Elle ouvre sa trace AVANT sa première passe — `passes: 0, motif_d_arret:
 * "en cours"` (`generation.controle_final.relire_et_corriger`) — et ne la
 * referme qu'à la fin, vingt à soixante minutes plus tard. Deux écrans
 * lisaient cette trace ouverte comme un résultat : la chaîne de production
 * l'affichait « en échec » (`passes` vaut zéro), et le bouton de livraison
 * restait offert pendant toute la relecture. Une seule lecture pour les deux
 * (règle 5).
 *
 * Un document DÉJÀ envoyé n'est plus en relecture, même si sa trace est
 * restée ouverte : c'est le cas d'une relecture tuée en route, que le gardien
 * `livrer_les_dossiers_oublies` a fini par livrer telle quelle. La condition
 * est celle du serveur (`organisations.suivi.relecture_en_cours`) — sans elle,
 * un tel dossier s'afficherait « en cours » pour toujours.
 */
export function controleFinalEnCours(
  job: Pick<JobDetail, "controle_final" | "delivery">,
): boolean {
  return (
    job.controle_final?.motif_d_arret === "en cours" &&
    job.delivery?.status !== "sent"
  );
}

/** La relecture finale a-t-elle RENDU sa trace ? Ni absente, ni ouverte. */
export function controleFinalRendu(
  job: Pick<JobDetail, "controle_final" | "delivery">,
): boolean {
  return Boolean(job.controle_final) && !controleFinalEnCours(job);
}

export interface Chapter {
  number: number;
  title: string;
  prompt_key: string;
  status: string;
  cost_eur: string;
  input_tokens: number;
  output_tokens: number;
  retry_count: number;
  error_message: string | null;
}

export interface Artifact {
  id: string;
  kind: string;
  status: string;
  download_url: string;
}

export interface JobDetail extends JobSummary {
  chapters: Chapter[];
  artifacts: Artifact[];
  customer_email: string;
  customer_id: string;
  offer_name: string;
  delivery: {
    status: string;
    sent_at: string | null;
  } | null;
  /** Ce que le dernier contrôle qualité a reproché au document.
   *
   * Vide quand rien n'a été retenu. Sans cette liste, l'écran affichait un
   * statut sans raison — et un statut sans raison ne se corrige pas. */
  qa_motifs?: { check: string; chapitre: number | null; detail: string }[];
  /** Les documents déposés par le client, tels que la génération les a lus.
   *
   * Vide pour un dossier sans document — ou lancé avant le 11/09/2026, date
   * à laquelle la génération a commencé à les lire. */
  documents_client?: DocumentClientLu[];
  /** Ce que la relecture finale a lu dans le document ASSEMBLÉ, et fait réécrire.
   *
   * Vide pour un dossier d'avant le 12/09/2026, ou qui n'est pas encore
   * arrivé à cette étape. */
  controle_final?: ControleFinal | null;
  /** Le crédit de cette étude a été rendu (lu dans le journal, pas le statut).
   *
   * Vrai : « Relancer » serait refusé au premier débit, seul « Rétablir » a
   * un sens — c'est lui qui reprend le crédit. */
  credits_restitues?: boolean;
}

export interface ControleFinal {
  passes: number;
  anomalies_au_depart: number;
  anomalies_restantes: number;
  chapitres_reecrits: number[];
  restantes: string[];
  motif_d_arret: string;
}

export interface DocumentClientLu {
  nom: string;
  statut: "lu" | "tronque" | "illisible" | "non_lu";
  statut_libelle: string;
  caracteres_extraits: number;
  caracteres_retenus: number;
  motif: string;
  depose_le: string | null;
  texte_efface: boolean;
}

export interface Incident {
  id: string;
  title: string;
  severity: string;
  status: string;
  created_at: string;
  resolved_at: string | null;
  job_id: string | null;
  order_id: string | null;
  details: Record<string, unknown>;
}

/** Réponse de `POST /incidents/resoudre-tout/` : ce qui a été (ou serait,
 *  en simulation) soldé, et les verrous de livraison conservés. */
export interface SoldeIncidents {
  simulation: boolean;
  a_resoudre: number;
  resolus: number;
  par_gravite: Record<string, number>;
  verrous_conserves: { id: string; job_id: string | null; titre: string }[];
  identifiants: string[];
}

export interface SystemStatus {
  api: string;
  email_stub: boolean;
  ai_stub: boolean;
}

export interface GenerateRequest {
  deliverable_type: string;
  customer_email: string;
  first_name?: string;
  last_name?: string;
  company_name?: string;
  SECTEUR: string;
  PAYS: string;
  PROJET: string;
  ZONE: string;
  ELEMENTS_A_RETENIR?: string;
  DEMANDES_SPECIFIQUES?: string;
  CONCURRENTS?: string;
  CAPITAL_INITIAL?: string;
  FORME_JURIDIQUE?: string;
  MODELE_REVENUS?: string;
  EQUIPE?: string;
  OBJECTIF_STRATEGIQUE?: string;
  HORIZON_PLANIFICATION?: string;
  NOM_ENTREPRISE?: string;
  LOGO_URL?: string;
  COULEUR_PRINCIPALE?: string;
  COULEUR_SECONDAIRE?: string;
}

export interface GenerateResponse {
  job_id: string;
  status: string;
}

export interface CustomerSummary {
  id: string;
  email: string;
  first_name: string;
  last_name: string;
  company_name: string;
  customer_type: string;
  created_at: string;
  active_subscription: {
    tier: string;
    status: string;
    systeme_subscription_id: string;
  } | null;
}

export interface CustomerDetail extends CustomerSummary {
  subscriptions: {
    id: string;
    tier: string;
    status: string;
    systeme_subscription_id: string;
    starts_at: string | null;
    ends_at: string | null;
    created_at: string;
  }[];
  orders: OrderSummary[];
  credits_available: number;
  /** Abonnement B2B du lot 4. `null` si le contact n'appartient à aucune
   *  organisation. Distinct de `subscriptions`, qui décrit l'ancien flux
   *  Systeme.io : deux systèmes de crédits coexistent, et cet écran n'en
   *  connaissait qu'un. */
  organisation: {
    id: string;
    raison_sociale: string;
    statut: string;
    role: string;
    formule: string | null;
    credits_par_echeance: number;
    solde: number;
    solde_abonnement: number;
    solde_achete: number;
  } | null;
}

export interface OrderSummary {
  id: string;
  systeme_order_id: string;
  status: string;
  offer_name: string;
  offer_slug: string;
  deliverable_type: string;
  is_subscription: boolean;
  is_extra_credit: boolean;
  parent_order_id: string | null;
  period_year_month: string;
  customer_email: string;
  customer_id: string;
  purchased_at: string | null;
  created_at: string;
}

// --- API calls ---------------------------------------------------------------

export const api = {
  overview:           () => get<OverviewData>("/overview/"),
  jobs:               (status?: string) => get<JobSummary[]>("/jobs/", status ? { status } : undefined),
  job:                (id: string) => get<JobDetail>(`/jobs/${id}/`),
  jobCancel:          (id: string) => post<{ job_id: string; status: string }>(`/jobs/${id}/cancel/`, {}),
  jobRetablir:        (id: string) => post<{ job_id: string; status: string; message: string }>(`/jobs/${id}/retablir/`, {}),
  jobRelaunch:        (id: string) => post<GenerateResponse>(`/jobs/${id}/relaunch/`, {}),
  jobRedeliver:       (id: string) => post<{ job_id: string; status: string }>(`/jobs/${id}/redeliver/`, {}),
  jobReverifier:      (id: string) => post<{ job_id: string; qa_status: string; passed: boolean; echecs: number }>(`/jobs/${id}/reverifier/`, {}),
  jobSendEmail:       (id: string) => post<{ job_id: string; status: string }>(`/jobs/${id}/send-email/`, {}),
  // Ce qui a quitté le document client et ce qui reste à vérifier — pour la
  // gérante seule, jamais un fichier du dossier (GramGold, 30/11/2026).
  jobControle:        (id: string) => telechargerFichier(`/jobs/${id}/controle/`, `controle-${id.slice(0, 8)}.docx`),
  incidents:          () => get<Incident[]>("/incidents/"),
  incidentResolve:    (id: string) => post<{ id: string; status: string }>(`/incidents/${id}/resolve/`, {}),
  incidentsResoudreTout: (simulation = false) =>
    post<SoldeIncidents>("/incidents/resoudre-tout/", { simulation }),
  system:             () => get<SystemStatus>("/system/"),
  generate:           (req: GenerateRequest) => post<GenerateResponse>("/generate/", req),
  customers:          (type?: string) => get<CustomerSummary[]>("/customers/", type ? { type } : undefined),
  customer:           (id: string) => get<CustomerDetail>(`/customers/${id}/`),
  orders:             (params?: Record<string, string>) => get<OrderSummary[]>("/orders/", params),
};
