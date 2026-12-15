/** Le texte de l'accord d'accès à l'espace, écrit UNE fois.
 *
 * Il est proposé à trois endroits — l'inscription, « Mon compte », le dépôt
 * d'un signalement — et c'est le même engagement aux trois : trois rédactions
 * finiraient par promettre trois choses.
 *
 * Chaque phrase dit quelque chose que le serveur fait vraiment : l'accord est
 * facultatif (le compte s'ouvre sans lui), il se retire depuis « Mon compte »
 * (`/api/espace/acces-assistance/`), chaque ouverture de l'espace par
 * l'équipe envoie un courriel au titulaire, et une session d'assistance ne
 * peut ouvrir aucun paiement (`espace(interdit_en_assistance=True)`) — mais
 * elle peut commander avec des crédits déjà acquis, et le texte le dit.
 */
export const ACCORD_ASSISTANCE =
  "J'autorise l'équipe EVKHA à accéder à mon espace (dossiers, documents " +
  "déposés, livrables) lorsque c'est nécessaire pour résoudre un problème " +
  "que je rencontre.";

export const ACCORD_ASSISTANCE_PRECISIONS =
  "Facultatif. Sans cet accord, l'équipe ne peut pas ouvrir votre espace. " +
  "Un courriel vous est envoyé à chaque accès. L'équipe ne peut y faire " +
  "aucun paiement ni achat en votre nom ; elle peut relancer un document " +
  "avec vos crédits déjà acquis. L'accord se retire à tout moment depuis " +
  "« Mon compte ».";
