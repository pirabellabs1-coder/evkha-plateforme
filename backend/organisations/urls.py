"""Routes de l'espace client (lot 4).

Préfixe `/api/espace/`, distinct de `/api/dashboard/` : le middleware du
dashboard protège ce dernier par un jeton partagé, et laisser les deux sous le
même préfixe ferait passer l'espace client par une authentification qui ne
distingue pas les organisations.
"""
from __future__ import annotations

from django.urls import path
from facturation import vues as vues_factures

from . import vues_espace as vues

app_name = "espace"

urlpatterns = [
    path("connexion/", vues.connexion, name="connexion"),
    path("deconnexion/", vues.deconnexion, name="deconnexion"),
    path("moi/", vues.moi, name="moi"),
    # Changer son mot de passe ferme TOUTES les sessions : c'est le seul
    # recours de quelqu'un dont le jeton a fuite.
    path(
        "mot-de-passe/",
        vues.changer_mot_de_passe,
        name="mot-de-passe",
    ),
    # Son prénom et son nom. Pas son adresse : elle est l'identifiant de
    # connexion, et son changement passe par une confirmation dans la boîte
    # visée — voir la route suivante.
    path("profil/", vues.modifier_son_profil, name="profil"),
    path("adresse/", vues.demander_une_nouvelle_adresse, name="adresse"),
    path("credits/", vues.journal_credits, name="credits"),
    # Achat de credits a l'unite : la page publique en annonce le tarif
    # depuis le premier jour, et aucun chemin ne permettait de les payer.
    path(
        "credits/acheter/",
        vues.acheter_des_credits,
        name="acheter-des-credits",
    ),
    # Agregation mensuelle : le journal ligne a ligne ne dit pas si la formule
    # est la bonne, c'est pourtant LA question d'un abonne.
    path("consommation/", vues.consommation, name="consommation"),
    path("clients-finaux/", vues.clients_finaux, name="clients-finaux"),
    path(
        "clients-finaux/<str:client_id>/archiver/",
        vues.archiver_client_final,
        name="client-final-archiver",
    ),
    # Travailler par client : la fiche, ses projets ou marques, et le
    # questionnaire pre-rempli de ce qu'on a deja dit pour ce projet.
    path(
        "clients-finaux/<str:client_id>/",
        vues.fiche_client,
        name="client-final",
    ),
    path(
        "clients-finaux/<str:client_id>/logo/",
        vues.logo_client,
        name="client-final-logo",
    ),
    path(
        "clients-finaux/<str:client_id>/projets/",
        vues.creer_projet,
        name="client-final-projets",
    ),
    path(
        "projets/<str:projet_id>/reponses/<str:type_document>/",
        vues.reponses_du_projet,
        name="projet-reponses",
    ),
    path("marque/", vues.marque, name="marque"),
    path("catalogue/", vues.catalogue, name="catalogue"),
    path("commander/", vues.commander, name="commander"),
    path(
        "formulaire/<str:type_document>/",
        vues.formulaire,
        name="formulaire",
    ),
    path("fichiers/", vues.pieces_jointes, name="fichiers"),
    path(
        "fichiers/<str:piece_id>/supprimer/",
        vues.supprimer_piece_jointe,
        name="fichier-supprimer",
    ),
    path("livrables/", vues.livrables, name="livrables"),
    path("formules/", vues.formules, name="formules"),
    # Racheter une etude a l'unite depuis son espace. Le parcours le plus
    # frequent du public direct : l'etude de marche, puis le business plan au
    # moment d'aller voir la banque.
    path("etudes/", vues.etudes_a_l_unite, name="etudes"),
    # Les signalements : ce qu'un client remonte quand quelque chose ne va
    # pas. GET liste les siens, POST en depose un. Aucun droit particulier —
    # voir la vue : celui qui voit le probleme n'est pas toujours celui qui
    # gere l'abonnement.
    path("signalements/", vues.signalements, name="signalements"),
    # L'accord pour que l'équipe EVKHA entre dans l'espace : donné ou retiré
    # par qui gère les accès de l'organisation.
    path("acces-assistance/", vues.acces_assistance, name="acces-assistance"),
    # Les annonces d'EVKHA : ce qui s'affiche a la connexion.
    path("annonces/", vues.annonces, name="annonces"),
    path(
        "annonces/<str:annonce_id>/fermer/",
        vues.fermer_une_annonce,
        name="annonce-fermer",
    ),
    # Boutique : ce que le client a achete, et ce qu'il peut acheter.
    path("achats/", vues.mes_achats, name="achats"),
    path("factures/", vues_factures.factures_espace, name="factures"),
    path(
        "factures/<str:facture_id>/pdf/",
        vues_factures.facture_espace_pdf,
        name="facture-pdf",
    ),
    # Le depot d'un avis, rattache a l'achat qui en donne le droit.
    path(
        "achats/<str:achat_id>/avis/",
        vues.deposer_un_avis,
        name="espace-avis",
    ),
    path("achats/acheter/", vues.acheter_un_produit, name="achats-acheter"),
    # Les formations ACHETÉES, avec le contenu de leurs leçons : le seul
    # endroit qui le rend. Et l'ouverture du paiement depuis l'espace.
    path("formations/", vues.mes_formations, name="formations"),
    path(
        "formations/acheter/",
        vues.acheter_une_formation,
        name="formations-acheter",
    ),
    # Le suivi de l'eleve : ce qu'il a ouvert et termine, et sa signature sur
    # une seance en presentiel. Les deux n'ecrivent que SA trace.
    path(
        "formations/lecons/<str:lecon_id>/",
        vues.suivre_une_lecon,
        name="formations-lecon",
    ),
    path(
        "formations/seances/<str:seance_id>/emargement/",
        vues.signer_sa_presence,
        name="formations-emargement",
    ),
    path("etudes/acheter/", vues.acheter_une_etude, name="etudes-acheter"),
    # Ouvre le paiement de la formule choisie. POST : elle a un effet chez
    # Stripe, et une adresse de paiement ne doit pas se retrouver dans un
    # historique de navigation ni dans un journal d'accès.
    path("paiement/", vues.ouvrir_le_paiement, name="paiement"),
    # Arrêter, reprendre, changer de formule. Trois gestes qui passaient par une
    # demande écrite qu'un humain d'EVKHA devait accorder ; ils ne demandent
    # plus rien à personne.
    path("abonnement/arreter/", vues.arreter_l_abonnement, name="abonnement-arreter"),
    path("abonnement/reprendre/", vues.reprendre_l_abonnement, name="abonnement-reprendre"),
    path("abonnement/formule/", vues.changer_de_formule, name="abonnement-formule"),
    path("demandes/", vues.demandes, name="demandes"),
    path("livrables/<str:job_id>/", vues.suivi_livrable, name="suivi"),
    # Renoncer a une etude en echec et recuperer son credit, sans passer
    # par un humain — voir `abandonner_livrable`.
    path(
        "livrables/<str:job_id>/abandonner/",
        vues.abandonner_livrable,
        name="abandonner",
    ),
    path("equipe/", vues.equipe, name="equipe"),
    path("equipe/inviter/", vues.inviter, name="equipe-inviter"),
    path(
        "equipe/<str:membre_id>/revoquer/",
        vues.revoquer,
        name="equipe-revoquer",
    ),
]
