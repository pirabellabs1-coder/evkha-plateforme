/** La mesure d'audience du site public : Google Analytics 4, APRÈS accord.
 *
 * Demande de la gérante du 01/12/2026 (« accès à Google Analytics »). Ce que
 * la CNIL exige pour un outil de mesure qui n'est pas exempté de
 * consentement, et que ce module tient :
 *
 * - **rien avant le choix** : ni script Google, ni cookie `_ga`. Le script
 *   n'est ajouté à la page qu'au clic sur « Accepter », ou à une visite
 *   suivante si l'accord est encore valable ;
 * - **refuser aussi simple qu'accepter** : deux boutons de même poids, au
 *   même niveau (`BandeauCookies.tsx`) ;
 * - **revenir sur son choix à tout moment** : le lien « Gérer les cookies » du
 *   pied de page rouvre le bandeau ; retirer l'accord efface les cookies
 *   `_ga` posés sur le domaine et coupe la mesure ;
 * - **un choix qui ne dure pas toujours** : l'accord est redemandé après
 *   13 mois, le refus après 6 (`DUREES`).
 *
 * L'identifiant de mesure vient du serveur (`/api/public/reglages/`, clé
 * `mesure.ga_id`, réglage `EVKHA_GA_ID` dans Coolify) : vide, le site ne
 * mesure rien et n'affiche AUCUN bandeau — demander l'accord pour un outil
 * absent serait un mensonge.
 *
 * L'état vit hors de React (un petit magasin lu par `useSyncExternalStore`) :
 * le bandeau et le lien du pied de page le partagent sans contexte.
 */
import { useSyncExternalStore } from "react";

const BASE = import.meta.env.VITE_API_URL ?? "";

/** Où le choix est gardé, dans le navigateur du visiteur. */
export const CLE_DU_CHOIX = "evkha-mesure-audience";

/** Le serveur valide déjà ce format (`vues_publiques.identifiant_de_mesure`) ;
 *  on le revérifie avant de s'en servir dans une adresse et une clé. */
const FORMAT_DE_L_IDENTIFIANT = /^G-[A-Z0-9]{4,16}$/;

const MOIS = 30 * 24 * 60 * 60 * 1000;
/** Durée de validité d'un choix, en millisecondes. */
export const DUREES = { accepte: 13 * MOIS, refuse: 6 * MOIS } as const;

export type Choix = "accepte" | "refuse";

type Etat = {
  /** `null` tant que les réglages ne sont pas lus. Vide : aucune mesure. */
  identifiant: string | null;
  /** Le choix encore valable du visiteur, ou `null` s'il n'en a pas fait. */
  choix: Choix | null;
  /** Le bandeau est-il à l'écran ? */
  ouvert: boolean;
};

let etat: Etat = { identifiant: null, choix: lireLeChoix(), ouvert: false };
const abonnes = new Set<() => void>();

function changer(suite: Partial<Etat>) {
  etat = { ...etat, ...suite };
  abonnes.forEach((prevenir) => prevenir());
}

function sAbonner(prevenir: () => void) {
  abonnes.add(prevenir);
  return () => abonnes.delete(prevenir);
}

export function useMesureAudience(): Etat {
  return useSyncExternalStore(sAbonner, () => etat);
}

// ── Où, et avec quels mots ──────────────────────────────────────────────────

/** Les adresses qui ne sont PAS le site vitrine : les écrans de
 *  l'application (connexion, espaces, inscription, achat) et ceux qui lisent
 *  un secret dans leur adresse (`?jeton=`, `?session=` : définition du mot de
 *  passe, confirmation d'adresse, retours de paiement). Aucun bandeau, et
 *  aucune mesure même après un accord : une adresse complète envoyée à Google
 *  y emporterait un identifiant de connexion encore valable.
 *
 *  La MÊME liste que le bloc `ecrans-de-l-application` de `nginx.conf` et ses
 *  deux retours de paiement ; `la-mesure-d-audience-attend-l-accord.test.tsx`
 *  compare les deux (règle 5). */
export const HORS_DU_SITE = [
  "/admin",
  "/espace",
  "/login",
  "/inscription",
  "/acheter",
  "/definir-mot-de-passe",
  "/mot-de-passe-oublie",
  "/confirmer-adresse",
  "/boutique/retour",
  "/formations/retour",
];

export function estUnePagePublique(chemin: string): boolean {
  return !HORS_DU_SITE.some((prefixe) => chemin === prefixe || chemin.startsWith(`${prefixe}/`));
}

export const TEXTES_DU_BANDEAU = {
  nom: "Cookies de mesure d'audience",
  titre: "Nous aider à améliorer le site ?",
  texte:
    "Avec votre accord, EVKHA mesure la fréquentation du site avec Google Analytics, pour savoir quelles pages vous sont utiles. Sans accord, aucun cookie de mesure n'est déposé. Vous pouvez changer d'avis à tout moment par le lien « Gérer les cookies » en bas de page.",
  enSavoirPlus: "En savoir plus",
  refuser: "Refuser",
  accepter: "Accepter",
};

// ── Le choix gardé ──────────────────────────────────────────────────────────

function lireLeChoix(): Choix | null {
  try {
    const brut = window.localStorage.getItem(CLE_DU_CHOIX);
    if (!brut) return null;
    const { choix, le } = JSON.parse(brut) as { choix?: unknown; le?: unknown };
    if ((choix !== "accepte" && choix !== "refuse") || typeof le !== "number") return null;
    // Une date à venir (horloge décalée) ne prolonge pas un choix.
    if (le > Date.now()) return null;
    return Date.now() - le < DUREES[choix] ? choix : null;
  } catch {
    // Stockage interdit ou valeur illisible : on redemande, on ne suppose rien.
    return null;
  }
}

function garderLeChoix(choix: Choix) {
  try {
    window.localStorage.setItem(CLE_DU_CHOIX, JSON.stringify({ choix, le: Date.now() }));
  } catch {
    // Navigation privée stricte : le choix vaut pour cette visite seulement.
  }
}

// ── Google Analytics ────────────────────────────────────────────────────────

type FenetreMesuree = Window & { dataLayer?: unknown[]; gtag?: (...args: unknown[]) => void } & Record<
    string,
    unknown
  >;

/** L'identifiant dont le script est déjà dans la page, s'il y en a un. */
let charge: string | null = null;

/** Treize mois, en secondes : la durée du cookie `_ga`, qui ne se prolonge
 *  pas à chaque visite (`cookie_update: false`). Par défaut, GA le pose pour
 *  deux ans et le renouvelle à chaque requête. */
const DUREE_DU_COOKIE = Math.round(DUREES.accepte / 1000);

/** Le drapeau que gtag.js lit AVANT chaque envoi : vrai, rien ne part. C'est
 *  lui qui coupe la mesure, pas la seule mise à jour du consentement — en
 *  mode « consentement », GA4 enverrait encore des requêtes sans cookie. */
function drapeauDArret(identifiant: string) {
  return `ga-disable-${identifiant}`;
}

/** Mesure-t-on à cette adresse ? Seulement sur le site vitrine, et seulement
 *  avec un accord. Appelée AVANT chaque changement d'adresse (voir
 *  `surveillerLesChangementsDAdresse`) : la mesure automatique de GA4 envoie
 *  une page vue à chaque changement d'historique, et l'espace client ne doit
 *  jamais en recevoir une. */
function ajusterLaPortee(adresse: string | URL | null | undefined) {
  if (!charge) return;
  let chemin = window.location.pathname;
  try {
    if (adresse != null) chemin = new URL(String(adresse), window.location.href).pathname;
  } catch {
    // Adresse illisible : on garde le chemin courant.
  }
  (window as unknown as FenetreMesuree)[drapeauDArret(charge)] = !(
    etat.choix === "accepte" && estUnePagePublique(chemin)
  );
}

let surveille = false;

/** Pose le drapeau d'arrêt AVANT que l'adresse change. Installé avant le
 *  script de Google : son propre suivi de l'historique enveloppe donc le
 *  nôtre, et lit un drapeau déjà juste. */
function surveillerLesChangementsDAdresse() {
  if (surveille) return;
  surveille = true;
  for (const methode of ["pushState", "replaceState"] as const) {
    const originale = window.history[methode];
    window.history[methode] = function (this: History, donnees: unknown, titre: string, adresse?: string | URL | null) {
      ajusterLaPortee(adresse);
      return originale.call(this, donnees, titre, adresse);
    };
  }
  // Retour arrière : notre écouteur est enregistré avant celui de Google.
  window.addEventListener("popstate", () => ajusterLaPortee(null), true);
}

function chargerGoogleAnalytics(identifiant: string) {
  const fenetre = window as unknown as FenetreMesuree;
  // Au retour d'un accord retiré dans la même visite : le script est déjà
  // là, on rouvre seulement la mesure.
  if (charge === identifiant) {
    ajusterLaPortee(null);
    fenetre.gtag?.("consent", "update", { analytics_storage: "granted" });
    return;
  }
  charge = identifiant;
  ajusterLaPortee(null);
  surveillerLesChangementsDAdresse();
  fenetre.dataLayer = fenetre.dataLayer ?? [];
  fenetre.gtag = function gtag() {
    // gtag.js lit des objets `arguments`, pas des tableaux.
    // eslint-disable-next-line prefer-rest-params
    fenetre.dataLayer!.push(arguments);
  };
  fenetre.gtag("consent", "default", {
    analytics_storage: "granted",
    ad_storage: "denied",
    ad_user_data: "denied",
    ad_personalization: "denied",
  });
  fenetre.gtag("js", new Date());
  fenetre.gtag("config", identifiant, {
    // Aucune publicité, aucun signal Google : la fréquentation seule.
    allow_google_signals: false,
    allow_ad_personalization_signals: false,
    // Le cookie reste sur l'hôte où l'accord a été donné (le choix, lui, vit
    // dans le `localStorage` de cette origine), et pas plus de 13 mois.
    cookie_domain: "none",
    cookie_expires: DUREE_DU_COOKIE,
    cookie_update: false,
  });
  const balise = document.createElement("script");
  balise.async = true;
  balise.src = `https://www.googletagmanager.com/gtag/js?id=${encodeURIComponent(identifiant)}`;
  document.head.appendChild(balise);
}

/** Les domaines sur lesquels un cookie de cet hôte a pu être posé : l'hôte
 *  seul, puis chacun de ses parents, jamais le suffixe public (`.fr`). */
export function domainesDuCookie(hote: string): string[] {
  const morceaux = hote.split(".");
  const domaines = [""];
  for (let i = 0; i < morceaux.length - 1; i++) domaines.push(`.${morceaux.slice(i).join(".")}`);
  return domaines;
}

/** Efface les cookies `_ga` de l'hôte et de ses domaines parents. */
function effacerLesCookiesDeMesure() {
  const noms = document.cookie
    .split(";")
    .map((paire) => paire.split("=")[0].trim())
    .filter((nom) => nom === "_ga" || nom.startsWith("_ga_"));
  for (const nom of noms) {
    for (const domaine of domainesDuCookie(window.location.hostname)) {
      const portee = domaine ? `; domain=${domaine}` : "";
      document.cookie = `${nom}=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/${portee}`;
    }
  }
}

/** Coupe la mesure tout de suite, puis efface ses cookies. */
function couperGoogleAnalytics() {
  const fenetre = window as unknown as FenetreMesuree;
  if (charge) fenetre[drapeauDArret(charge)] = true;
  fenetre.gtag?.("consent", "update", { analytics_storage: "denied" });
  effacerLesCookiesDeMesure();
}

// ── Ce que l'interface appelle ──────────────────────────────────────────────

let lecture: Promise<void> | null = null;

/** Lit l'identifiant de mesure une fois par visite, puis applique le choix
 *  déjà fait (ou ouvre le bandeau). */
export function demarrerLaMesure(): Promise<void> {
  if (lecture) return lecture;
  lecture = (async () => {
    let identifiant = "";
    try {
      const reponse = await fetch(`${BASE}/api/public/reglages/`, {
        headers: { Accept: "application/json" },
      });
      if (reponse.ok) {
        const corps = (await reponse.json()) as { mesure?: { ga_id?: unknown } };
        const lu = corps.mesure?.ga_id;
        identifiant = typeof lu === "string" && FORMAT_DE_L_IDENTIFIANT.test(lu) ? lu : "";
      }
    } catch {
      // Réglages illisibles : on ne mesure pas. Ne rien charger est le seul
      // défaut qui ne trompe personne.
    }
    changer({ identifiant, ouvert: Boolean(identifiant) && etat.choix === null });
    if (identifiant && etat.choix === "accepte") chargerGoogleAnalytics(identifiant);
    // Accord expiré ou refusé : un `_ga` resté d'avant ne doit pas survivre.
    else effacerLesCookiesDeMesure();
  })();
  return lecture;
}

export function choisir(choix: Choix) {
  garderLeChoix(choix);
  changer({ choix, ouvert: false });
  if (!etat.identifiant) return;
  if (choix === "accepte") chargerGoogleAnalytics(etat.identifiant);
  else couperGoogleAnalytics();
}

/** Le lien « Gérer les cookies » : rouvre le bandeau. */
export function rouvrirLeChoix() {
  if (etat.identifiant) changer({ ouvert: true });
}

/** Pour les tests : remet le module dans l'état d'une page neuve. */
export function remettreAZero() {
  lecture = null;
  charge = null;
  surveille = false;
  etat = { identifiant: null, choix: lireLeChoix(), ouvert: false };
  abonnes.forEach((prevenir) => prevenir());
}
