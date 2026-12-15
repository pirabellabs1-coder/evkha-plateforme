/** Accès au catalogue commercial, sans jeton.
 *
 * C'est le seul appel de l'application qui ne porte pas d'authentification :
 * la page partenaires s'adresse à qui n'a pas encore de compte. Il vit donc
 * dans son propre module, à l'écart de `espace/api.ts` où chaque requête
 * attache un jeton nominatif.
 */

export type FormulePublique = {
  code: string;
  libelle: string;
  credits_par_echeance: number;
  prix_mensuel_cents: number;
  prix_credit_supplementaire_cents: number;
  /** Calculé par le serveur : prix mensuel ÷ crédits. Jamais recalculé ici —
   *  deux formules de calcul finiraient par diverger (règle 5). */
  cout_par_livrable_cents: number;
  devise: string;
  avantages: string[];
  mise_en_avant: boolean;
};

/** Racine de l'API. Exportee : la boutique s'y adosse plutot que d'en
 *  redeclarer une, ce qui ferait deux adresses du meme serveur. */
export const BASE = import.meta.env.VITE_API_URL ?? "";

export async function chargerFormules(): Promise<FormulePublique[]> {
  const reponse = await fetch(`${BASE}/api/public/formules/`, {
    headers: { Accept: "application/json" },
  });
  if (!reponse.ok) {
    throw new Error(`Catalogue indisponible (${reponse.status})`);
  }
  const charge = (await reponse.json()) as { formules?: unknown } | null;
  // Une réponse 200 sans la liste attendue (`{}`, la page d'un relais) n'est
  // PAS un catalogue vide : rendre `[]` ferait lire une panne comme « aucune
  // formule à vendre » (règle 1).
  if (!Array.isArray(charge?.formules)) {
    throw new Error("Catalogue illisible : liste des formules absente");
  }
  return charge.formules as FormulePublique[];
}

/** Montant en euros, sans centimes quand il n'y en a pas.
 *
 * « 129 € » et non « 129,00 € » pour un prix rond, mais « 64,50 € » garde ses
 * décimales : c'est ainsi que la page est écrite aujourd'hui, et un tarif
 * affiché autrement qu'attendu se lit comme une erreur.
 */
export function euros(cents: number): string {
  const montant = cents / 100;
  return new Intl.NumberFormat("fr-FR", {
    style: "currency",
    currency: "EUR",
    minimumFractionDigits: Number.isInteger(montant) ? 0 : 2,
    maximumFractionDigits: 2,
  }).format(montant);
}

export type Inscription = {
  raison_sociale: string;
  email: string;
  mot_de_passe: string;
  prenom?: string;
  nom?: string;
  formule?: string;
  /** Slug de l'étude achetée à l'unité, quand le visiteur vient de
   *  `/etudes`. Le compte est alors ouvert « à l'unité » et le paiement
   *  s'enchaîne aussitôt. */
  livrable?: string;
  /** La case « j'autorise l'équipe EVKHA à accéder à mon espace ». Seul
   *  `true` vaut accord côté serveur. */
  accord_assistance?: boolean;
};

export type CompteOuvert = {
  jeton: string;
  organisation: { id: string; raison_sociale: string };
  formule_demandee: string | null;
  /** Toujours `false` aujourd'hui : rien n'est encaissé, donc rien n'est
   *  activé. Le champ existe pour que l'interface n'ait pas à le deviner —
   *  et pour qu'elle n'ait rien à changer le jour où Stripe le fait passer à
   *  `true`. */
  abonnement_actif: boolean;
  demande_id: string | null;
  /** L'étude à payer, s'il y en a une. Rendue par le serveur plutôt que
   *  relue dans l'adresse : deux lectures de la même intention finissent
   *  toujours par diverger. */
  livrable_demande: string | null;
};

/** Refus du serveur, avec son code.
 *
 * Le `code` désigne le champ fautif sans comparer une phrase : un message
 * reformulé casserait silencieusement une interface qui se fie au texte.
 */
export class RefusInscription extends Error {
  readonly code: string;
  constructor(message: string, code: string) {
    super(message);
    this.code = code;
  }
}

export async function inscrire(saisie: Inscription): Promise<CompteOuvert> {
  const reponse = await fetch(`${BASE}/api/public/inscription/`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(saisie),
  });
  const charge: unknown = await reponse.json().catch(() => ({}));
  if (!reponse.ok) {
    const detail = charge as { erreur?: string; code?: string };
    throw new RefusInscription(
      detail.erreur ?? `Inscription impossible (${reponse.status})`,
      detail.code ?? "",
    );
  }
  return charge as CompteOuvert;
}

// ── Mot de passe : oublier, définir ─────────────────────────────────────────

/** Demande un lien de réinitialisation.
 *
 *  La réponse est **volontairement la même** que l'adresse existe ou non :
 *  distinguer les deux transformerait ce formulaire en annuaire. L'interface
 *  ne doit donc surtout pas essayer d'en déduire quoi que ce soit.
 */
export async function demanderUnLien(email: string): Promise<string> {
  const reponse = await fetch(`${BASE}/api/public/mot-de-passe/oublie/`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ email }),
  });
  // `erreur` et non `error` : les vues PUBLIQUES rendent `{"erreur": …}`
  // (`vues_publiques._refus`), là où celles de l'espace rendent `{"error": …}`.
  // Lire la clé anglaise ici perdait systématiquement le message du serveur au
  // profit du repli générique — un motif d'échec doit rester trouvable
  // (règle 2).
  const charge = (await reponse.json().catch(() => ({}))) as {
    message?: string;
    erreur?: string;
    code?: string;
  };
  if (!reponse.ok) {
    throw new RefusInscription(
      charge.erreur ?? `Demande impossible (${reponse.status})`,
      charge.code ?? "",
    );
  }
  return charge.message ?? "";
}

/** Pose le mot de passe depuis un lien reçu par courriel, et ouvre la session.
 *
 *  Sert aux deux parcours — activer une invitation, réinitialiser un oubli —
 *  parce que c'est le même geste côté serveur.
 */
export async function definirLeMotDePasse(saisie: {
  id: string;
  jeton: string;
  mot_de_passe: string;
}): Promise<{ jeton: string; email: string }> {
  const reponse = await fetch(`${BASE}/api/public/mot-de-passe/definir/`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(saisie),
  });
  // Même clé que ci-dessus, et même conséquence : c'est ce défaut qui rendait
  // MORTE la branche « lien plus valable » de `MotDePasse.tsx`, laquelle
  // propose de redemander un lien. Le message n'arrivait jamais jusqu'à elle.
  const charge = (await reponse.json().catch(() => ({}))) as {
    jeton?: string;
    email?: string;
    erreur?: string;
    code?: string;
  };
  if (!reponse.ok) {
    throw new RefusInscription(
      charge.erreur ?? `Impossible de définir le mot de passe (${reponse.status})`,
      charge.code ?? "",
    );
  }
  return { jeton: charge.jeton ?? "", email: charge.email ?? "" };
}

// ── Adresse de connexion : confirmer depuis le lien reçu ────────────────────

/** Applique le changement d'adresse porté par le lien reçu par courriel.
 *
 *  Sans jeton de session, et il le faut : la personne clique depuis sa boîte,
 *  souvent sur un autre appareil que celui où sa session est ouverte. Exiger
 *  une session rendrait le lien inutilisable pour ceux qui en ont le plus
 *  besoin — précisément ceux qui n'ont plus accès à l'ancienne adresse. Le
 *  lien EST la preuve : nous l'avons signé, il vaut trois jours, et il cesse
 *  de valoir dès qu'il a servi une fois.
 *
 *  Le refus se lit dans `erreur` et non dans `error` : c'est la clé que rend
 *  `_refus` de `vues_publiques.py`. Se tromper de clé ne casse rien de visible
 *  — le repli générique s'affiche —, mais le message précis du serveur est
 *  perdu, et c'est lui qui distingue un lien périmé d'une adresse prise
 *  entre-temps.
 */
export async function confirmerLAdresse(jetonDuLien: string): Promise<string> {
  const reponse = await fetch(`${BASE}/api/public/adresse/confirmer/`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ jeton: jetonDuLien }),
  });
  const charge = (await reponse.json().catch(() => ({}))) as {
    email?: string;
    erreur?: string;
    code?: string;
  };
  if (!reponse.ok) {
    throw new RefusInscription(
      charge.erreur ?? `Confirmation impossible (${reponse.status})`,
      charge.code ?? "",
    );
  }
  return charge.email ?? "";
}

// ── Achat d'un livrable à l'unité ───────────────────────────────────────────

export type LivrablePublic = {
  slug: string;
  libelle: string;
  /** `market_study`, `competitor_study`, `business_plan`, `business_strategy`. */
  type: string;
  prix_cents: number;
};

/** Catalogue des études achetables une par une, avec leur tarif.
 *
 *  Le prix vient du serveur, jamais d'une constante écrite ici. Une page qui
 *  annonce 149 € et un paiement qui en prélève 189 est le pire défaut possible
 *  sur un parcours d'achat, et c'est exactement ce que produit une seconde
 *  source (règle 5).
 */
export async function chargerLivrables(): Promise<LivrablePublic[]> {
  const reponse = await fetch(`${BASE}/api/public/livrables/`, {
    headers: { Accept: "application/json" },
  });
  if (!reponse.ok) {
    throw new Error(`Catalogue indisponible (${reponse.status})`);
  }
  const charge = (await reponse.json()) as { livrables?: unknown } | null;
  // Même garde que `chargerFormules` : une réponse 200 sans la liste attendue
  // lève une erreur, elle ne se lit pas comme un catalogue vide.
  if (!Array.isArray(charge?.livrables)) {
    throw new Error("Catalogue illisible : liste des livrables absente");
  }
  return charge.livrables as LivrablePublic[];
}

// ── Les formations de l'Académie ────────────────────────────────────────────

/** Une leçon telle que le public la voit : son intitulé, sa nature, sa durée.
 *  Jamais son contenu — l'adresse de la vidéo, le texte et le document sont ce
 *  que l'acheteur paie, et le serveur ne les rend pas ici. `en_apercu_libre`
 *  est une étiquette, pas un accès. */
export type LeconPublique = {
  /** La place dans le module, de 1 à n. */
  rang: number;
  titre: string;
  /** `video`, `texte`, `document` ou `quiz`. */
  nature: string;
  duree_minutes: number;
  en_apercu_libre: boolean;
};

export type ModulePublic = {
  /** La place dans le programme, de 1 à n. */
  rang: number;
  titre: string;
  description: string;
  lecons: LeconPublique[];
};

/** Une formation EN LIGNE, telle que `vues_formations.catalogue` la rend. Une
 *  formation que la gérante n'a pas publiée n'est pas dans la réponse. */
export type FormationPublique = {
  slug: string;
  titre: string;
  sous_titre: string;
  accroche: string;
  prix_cents: number;
  devise: string;
  duree_heures: number;
  heures_de_coaching: number;
  /** Encore rendu par le serveur, mais la page ne le SUIT PAS : une formation
   *  se vend par le paiement de la plateforme, pas par un lien extérieur
   *  (voir `Formations.BoutonDInscription`). */
  lien_d_achat: string;
  image: string;
  nombre_de_modules: number;
  modules: ModulePublic[];
};

/** Les formations en ligne, avec leur prix, leurs durées et leur programme.
 *
 *  Même règle que pour les études : ces chiffres viennent du serveur, jamais
 *  d'une constante écrite dans une page (règle 5). Les pages des formations
 *  ET celles des packs — le Pack Premium offre la Méthode P.O.P — lisent cette
 *  seule réponse.
 */
export async function chargerFormations(): Promise<FormationPublique[]> {
  const reponse = await fetch(`${BASE}/api/public/formations/`, {
    headers: { Accept: "application/json" },
  });
  if (!reponse.ok) {
    throw new Error(`Catalogue indisponible (${reponse.status})`);
  }
  const charge = (await reponse.json()) as { formations?: unknown } | null;
  // Même garde que `chargerFormules` : une réponse 200 sans la liste attendue
  // lève une erreur. Rendre `[]` ferait lire une panne comme « aucune
  // formation en ligne » — et les trois pages diraient « Indisponible » au
  // lieu de dire la panne (règle 1).
  if (!Array.isArray(charge?.formations)) {
    throw new Error("Catalogue illisible : liste des formations absente");
  }
  return charge.formations as FormationPublique[];
}

/** Ouvre le paiement d'une FORMATION en visiteur, et rend l'adresse Stripe.
 *
 *  `POST /api/public/formations/acheter/` (`vues_formations.acheter`). On
 *  n'envoie qu'un slug : le montant est celui de la formation, côté serveur.
 *  L'adresse e-mail est facultative — elle ne fait que préremplir la page du
 *  prestataire — et n'est envoyée que si elle est renseignée.
 *
 *  Une réponse 200 sans adresse (`{}`, la page d'un relais) est un REFUS, pas
 *  une adresse vide : l'écran naviguerait sinon vers nulle part (règle 1). */
export async function ouvrirLePaiementDUneFormation(
  formation: string,
  email = "",
): Promise<string> {
  const reponse = await fetch(`${BASE}/api/public/formations/acheter/`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(email ? { formation, email } : { formation }),
  });
  const charge = (await reponse.json().catch(() => ({}))) as {
    adresse?: unknown;
    erreur?: string;
    code?: string;
  };
  if (!reponse.ok) {
    throw new RefusInscription(
      charge.erreur ?? `Paiement impossible (${reponse.status})`,
      charge.code ?? "",
    );
  }
  if (typeof charge.adresse !== "string" || charge.adresse === "") {
    // Message vide : l'écran dit sa propre phrase de panne.
    throw new RefusInscription("", "illisible");
  }
  return charge.adresse;
}

export type AchatDeFormationConfirme = {
  /** `null` quand aucune session n'est ouverte par ce retour : le compte
   *  existait déjà, ou ce retour a déjà servi une fois. */
  jeton: string | null;
  /** Vrai quand la personne doit se connecter pour ouvrir sa formation. */
  connexion_requise: boolean;
  titre: string;
  slug: string;
};

/** Constitue l'achat d'une formation au retour du paiement. N'écrit AUCUN
 *  jeton : ce que l'écran en fait se décide dans
 *  `accueillirUnRetourDePaiement` (`espace/api.ts`).
 *
 *  `POST /api/public/formations/retour/` (`vues_formations.retour`). La
 *  réponse ne porte aucun contenu de leçon : le programme se lit dans
 *  l'espace, derrière une session.
 *
 *  Une réponse 200 qui ne nomme pas la formation est un REFUS : la lire comme
 *  une confirmation afficherait « votre formation est à vous » sur la page
 *  d'un relais (règle 1). */
export async function confirmerLAchatDUneFormation(
  session: string,
): Promise<AchatDeFormationConfirme> {
  const reponse = await fetch(`${BASE}/api/public/formations/retour/`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ session }),
  });
  const charge = (await reponse.json().catch(() => ({}))) as {
    jeton?: unknown;
    connexion_requise?: unknown;
    titre?: unknown;
    slug?: unknown;
    erreur?: string;
    code?: string;
  };
  if (!reponse.ok) {
    throw new RefusInscription(
      charge.erreur ?? `Confirmation impossible (${reponse.status})`,
      charge.code ?? "",
    );
  }
  if (typeof charge.slug !== "string" || charge.slug === "") {
    throw new RefusInscription("", "illisible");
  }
  return {
    ...sessionDUnRetour(charge),
    titre: typeof charge.titre === "string" ? charge.titre : "",
    slug: charge.slug,
  };
}

/** Destination d'un bouton « Commander » : la création de compte, avec
 *  l'étude choisie dans l'adresse.
 *
 *  La page d'inscription lit le slug, rappelle ce qu'on achète avec son prix,
 *  puis ouvre le paiement une fois le compte créé. Ici et non dans
 *  `NosEtudes.tsx` : l'accueil pose les mêmes liens, et deux écritures de la
 *  même adresse finiraient par diverger (règle 5).
 */
export function lienCommande(slug: string): string {
  return `/inscription?livrable=${encodeURIComponent(slug)}`;
}

/** L'identifiant de la carte d'une étude sur la page des études : la cible
 *  de sa barre d'ancres, et celle du parcours de l'accueil. Préfixé : un slug
 *  venu du serveur ne doit pas pouvoir prendre l'identifiant d'une section. */
export function ancreDeLEtude(slug: string): string {
  return `carte-${slug}`;
}

/** Ouvre le paiement et rend l'adresse Stripe où envoyer la personne.
 *
 *  L'adresse e-mail est facultative : Stripe la collecte de toute façon sur sa
 *  propre page, et c'est celle-là qui fait foi au retour. La demander avant ne
 *  sert qu'à pré-remplir.
 */
export async function ouvrirLePaiement(
  livrable: string,
  email = "",
): Promise<string> {
  const reponse = await fetch(`${BASE}/api/public/acheter/`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ livrable, email }),
  });
  const charge = (await reponse.json().catch(() => ({}))) as {
    adresse?: string;
    erreur?: string;
    code?: string;
  };
  if (!reponse.ok) {
    throw new RefusInscription(
      charge.erreur ?? `Paiement impossible (${reponse.status})`,
      charge.code ?? "",
    );
  }
  return charge.adresse ?? "";
}

/** Ce qu'un retour de paiement dit de la session, lu avec méfiance.
 *
 *  Le serveur rend `"jeton": string | null` et `"connexion_requise": boolean`
 *  (`authentification.ouvrir_la_session_d_un_achat`). Les deux se recoupent ;
 *  en cas de désaccord, c'est le refus qui gagne : un jeton absent, vide ou
 *  d'un autre type vaut `null`, et `connexion_requise` est vrai dès que l'un
 *  des deux le dit. Une seule lecture pour les deux retours — étude à
 *  produire et étude de boutique (règle 5).
 */
export function sessionDUnRetour(charge: {
  jeton?: unknown;
  connexion_requise?: unknown;
}): { jeton: string | null; connexion_requise: boolean } {
  const recu =
    typeof charge.jeton === "string" && charge.jeton.length > 0
      ? charge.jeton
      : null;
  return {
    jeton: recu,
    connexion_requise: recu === null || charge.connexion_requise === true,
  };
}

export type AchatConfirme = {
  /** `null` quand l'adresse du paiement appartient à un compte qui existait
   *  déjà : l'achat est livré sur ce compte, mais aucune session n'est
   *  ouverte. Stripe prouve qu'une carte a été encaissée, pas que le payeur
   *  possède l'adresse qu'il a saisie. */
  jeton: string | null;
  /** Vrai quand la personne doit se connecter pour retrouver son achat. */
  connexion_requise: boolean;
  /** Type de livrable, pour pré-sélectionner le bon formulaire de commande. */
  livrable: string;
  libelle: string;
};

/** Confirme le paiement au retour de Stripe. N'écrit AUCUN jeton.
 *
 *  On n'attend PAS le webhook : Stripe redirige le navigateur et poste son
 *  événement en parallèle, sans ordre garanti. Le serveur traite les deux de
 *  façon idempotente — celui qui arrive d'abord livre, l'autre ne fait rien.
 *
 *  Ce que l'écran fait du jeton — l'écrire, le laisser, proposer la connexion
 *  — se décide dans `accueillirUnRetourDePaiement` (`espace/api.ts`).
 */
export async function confirmerLePaiement(
  session: string,
): Promise<AchatConfirme> {
  const reponse = await fetch(`${BASE}/api/public/acheter/retour/`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ session }),
  });
  const charge = (await reponse.json().catch(() => ({}))) as {
    jeton?: string | null;
    connexion_requise?: boolean;
    livrable?: string;
    libelle?: string;
    erreur?: string;
    code?: string;
  };
  if (!reponse.ok) {
    throw new RefusInscription(
      charge.erreur ?? `Confirmation impossible (${reponse.status})`,
      charge.code ?? "",
    );
  }
  return {
    ...sessionDUnRetour(charge),
    livrable: charge.livrable ?? "",
    libelle: charge.libelle ?? "",
  };
}
