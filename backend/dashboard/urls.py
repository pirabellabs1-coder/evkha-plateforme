from __future__ import annotations

from django.urls import path
from facturation import vues as factures

from . import (
    actions,
    annonces,
    audience,
    boutique,
    formations,
    lettre,
    prospection,
    qualite,
    signalements,
    suivi_des_formations,
    supervision,
    views,
)

app_name = "dashboard"

urlpatterns = [
    path("overview/", views.overview, name="overview"),
    # L'audience du site : ressources gratuites et lettre (24/11/2026).
    path("audience/", audience.liste, name="audience"),
    # Tags des contacts (demande du 01/12/2026).
    path("audience/tags/", audience.tags, name="audience-tags"),
    path("audience/tags/<str:tag_id>/", audience.tag, name="audience-tag"),
    path(
        "audience/tags/<str:tag_id>/adresses/",
        audience.tag_adresses,
        name="audience-tag-adresses",
    ),
    path(
        "audience/<str:contact_id>/tags/",
        audience.contact_tags,
        name="audience-contact-tags",
    ),
    # La lettre d'information (26/11/2026) : rédiger, programmer, automatiser.
    # Factures émises par la plateforme (07/12/2026).
    path("facturation/reglages/", factures.reglages, name="facturation-reglages"),
    path("facturation/factures/", factures.factures_admin, name="facturation-factures"),
    path(
        "facturation/factures/<str:facture_id>/pdf/",
        factures.facture_admin_pdf,
        name="facturation-facture-pdf",
    ),
    path(
        "facturation/factures/<str:facture_id>/renvoyer/",
        factures.renvoyer_admin,
        name="facturation-renvoyer",
    ),
    path(
        "facturation/encaissements/<str:encaissement_id>/emettre/",
        factures.emettre_admin,
        name="facturation-emettre",
    ),
    path("lettre/", lettre.resume, name="lettre-resume"),
    path("lettre/lettres/", lettre.lettres, name="lettre-lettres"),
    path("lettre/lettres/<str:lettre_id>/", lettre.lettre, name="lettre-lettre"),
    path(
        "lettre/lettres/<str:lettre_id>/statistiques/",
        lettre.statistiques,
        name="lettre-statistiques",
    ),
    path("lettre/destinataires/", lettre.destinataires, name="lettre-destinataires"),
    path(
        "lettre/lettres/<str:lettre_id>/programmer/",
        lettre.programmer,
        name="lettre-programmer",
    ),
    path("lettre/lettres/<str:lettre_id>/annuler/", lettre.annuler, name="lettre-annuler"),
    path("lettre/apercu/", lettre.apercu, name="lettre-apercu"),
    path("lettre/essai/", lettre.essai, name="lettre-essai"),
    path("lettre/images/", lettre.image, name="lettre-image"),
    path("lettre/abonnes/", lettre.ajouter_des_abonnes, name="lettre-abonnes"),
    path("lettre/modeles/", lettre.modeles, name="lettre-modeles"),
    path("lettre/modeles/<str:modele_id>/", lettre.modele, name="lettre-modele"),
    path("lettre/automatisations/", lettre.automatisations, name="lettre-automatisations"),
    path(
        "lettre/automatisations/<str:automatisation_id>/",
        lettre.automatisation,
        name="lettre-automatisation",
    ),
    path("audience.csv", audience.liste_csv, name="audience-csv"),
    path(
        "audience/<str:contact_id>/desinscrire/",
        audience.desinscrire,
        name="audience-desinscrire",
    ),
    path(
        "audience/<str:contact_id>/supprimer/",
        audience.supprimer,
        name="audience-supprimer",
    ),
    # Rapport interne de qualité : ce que la production a corrigé (29/09/2026).
    path("qualite/", qualite.rapport_qualite, name="rapport-qualite"),
    # Jobs
    path("jobs/", views.jobs_list, name="jobs-list"),
    # AVANT `jobs/<job_id>/` : Django prend la première route qui correspond,
    # et `<str:job_id>` avalerait « <id>/brief » comme un identifiant.
    path("jobs/<str:job_id>/brief/", views.job_brief, name="job-brief"),
    path("jobs/<str:job_id>/mesure/", views.job_mesure, name="job-mesure"),
    path("jobs/<str:job_id>/regenerer/", views.job_regenerer, name="job-regenerer"),
    path("jobs/<str:job_id>/assembler/", views.job_assembler, name="job-assembler"),
    path("jobs/<str:job_id>/supprimer/", views.job_supprimer, name="job-supprimer"),
    path("jobs/<str:job_id>/", views.job_detail, name="job-detail"),
    path("jobs/<str:job_id>/cancel/", views.job_cancel, name="job-cancel"),
    path("jobs/<str:job_id>/retablir/", views.job_retablir, name="job-retablir"),
    path(
        "jobs/<str:job_id>/rendre-visible/", views.job_rendre_visible, name="job-rendre-visible"
    ),
    path("jobs/<str:job_id>/logo/", views.job_logo, name="job-logo"),
    path("jobs/<str:job_id>/controle/", views.job_controle, name="job-controle"),
    path("jobs/<str:job_id>/relaunch/", views.job_relaunch, name="job-relaunch"),
    path("jobs/<str:job_id>/redeliver/", views.job_redeliver, name="job-redeliver"),
    path("jobs/<str:job_id>/reverifier/", views.job_reverifier, name="job-reverifier"),
    path("jobs/<str:job_id>/send-email/", views.job_send_email, name="job-send-email"),
    # Signalements clients, et l'assistance qui va avec.
    #
    # `assistances/` AVANT `<str:signalement_id>/` : Django prend la premiere
    # route qui correspond, et un motif attrape-tout avalerait le mot.
    # `<uuid:…>` et non `<str:…>` : ces vues filtrent un `UUIDField`, et une
    # valeur mal formee y leve `ValidationError` — donc une erreur 500 sur une
    # adresse tapee de travers. Le convertisseur rend un 404 propre avant meme
    # d'entrer dans la vue. Le reste de ce fichier utilise `<str:…>` et porte
    # le meme defaut ; on ne le reproduit pas ici.
    path("signalements/", signalements.liste, name="signalements"),
    path(
        "signalements/assistances/",
        signalements.assistances,
        name="signalements-assistances",
    ),
    path(
        "signalements/assistances/<uuid:jeton_id>/fermer/",
        signalements.fermer_une_assistance,
        name="signalements-assistance-fermer",
    ),
    path(
        "signalements/<uuid:signalement_id>/traiter/",
        signalements.traiter,
        name="signalement-traiter",
    ),
    path(
        "signalements/<uuid:signalement_id>/supprimer/",
        signalements.supprimer,
        name="signalement-supprimer",
    ),
    path(
        "organisations/<uuid:organisation_id>/assistance/",
        signalements.ouvrir_assistance,
        name="organisation-assistance",
    ),
    # Incidents
    path("incidents/", views.incidents_list, name="incidents-list"),
    path("incidents/resoudre-tout/", views.incidents_resoudre_tout, name="incidents-resoudre-tout"),
    path("incidents/<str:incident_id>/resolve/", views.incident_resolve, name="incident-resolve"),
    # Clients
    path("customers/", views.customers_list, name="customers-list"),
    path("customers/<str:customer_id>/", views.customer_detail, name="customer-detail"),
    # Commandes
    path("orders/", views.orders_list, name="orders-list"),
    # Supervision (refonte de l'espace administrateur) — lecture seule
    path("supervision/synthese/", supervision.synthese, name="supervision-synthese"),
    path("supervision/evolution/", supervision.evolution, name="supervision-evolution"),
    path(
        "supervision/organisations/",
        supervision.organisations,
        name="supervision-organisations",
    ),
    path("supervision/demandes/", supervision.demandes, name="supervision-demandes"),
    # Suivi des paiements : aboutis, en cours, abandonnes. Rien n'etait
    # enregistre — une session ouverte puis delaissee ne laissait aucune trace.
    path(
        "supervision/transactions/",
        supervision.transactions,
        name="supervision-transactions",
    ),
    path(
        "supervision/transactions/<str:transaction_id>/relancer/",
        supervision.relancer_la_transaction,
        name="supervision-transaction-relancer",
    ),
    path("supervision/suites/", supervision.suites_a_proposer, name="supervision-suites"),
    path(
        "supervision/suites/<uuid:commande_id>/envoyer/",
        supervision.envoyer_la_suite,
        name="supervision-suite-envoyer",
    ),
    path(
        "supervision/suites/<uuid:commande_id>/ecarter/",
        supervision.ecarter_la_suite,
        name="supervision-suite-ecarter",
    ),
    path(
        "supervision/suites/<uuid:commande_id>/reprendre/",
        supervision.reprendre_la_suite,
        name="supervision-suite-reprendre",
    ),
    # Actions d'administration : elles remplacent l'usage de /admin/ Django.
    path("supervision/formules/", actions.formules, name="supervision-formules"),
    # Les annonces : redigees ici, envoyees par courriel ET affichees dans les
    # espaces clients a la connexion suivante.
    path("annonces/", annonces.annonces, name="annonces"),
    path("annonces/<str:annonce_id>/", annonces.annonce, name="annonce"),
    path(
        "annonces/<str:annonce_id>/envoyer/",
        annonces.envoyer,
        name="annonce-envoyer",
    ),
    path(
        "annonces/<str:annonce_id>/lecteurs/",
        annonces.lecteurs,
        name="annonce-lecteurs",
    ),
    # La boutique : ajouter, modifier, retirer un produit, et voir ses
    # ventes. Le catalogue s'elargit chaque mois et ne doit jamais
    # repasser par un developpeur.
    path("boutique/", boutique.produits, name="boutique"),
    path("boutique/ventes/", boutique.ventes, name="boutique-ventes"),
    # `avis/` AVANT le motif a parametre : sans cela, « avis » serait lu comme
    # l'identifiant d'un produit.
    path("boutique/avis/<str:avis_id>/", boutique.avis_un, name="boutique-avis-un"),
    path("boutique/<str:produit_id>/", boutique.produit, name="boutique-produit"),
    path("boutique/<str:produit_id>/avis/", boutique.avis, name="boutique-avis"),
    # Les formations : la fiche, ses modules, et les lecons de chaque module.
    # Aucune de ces routes n'accepte DELETE : un module ou une lecon se retire
    # et se retablit, une formation se met hors ligne.
    #
    # `modules/` et `lecons/` AVANT le motif a parametre, pour la raison ecrite
    # plus haut. `<str:…>` et non `<uuid:…>` : l'identifiant est lu DANS la vue
    # (`formations._trouver`), qui rend un 404 dans la forme `{"erreur",
    # "code"}` — le 404 du routeur est une page, que l'ecran ne sait pas lire.
    path("formations/", formations.formations, name="formations"),
    path(
        "formations/modules/<str:module_id>/",
        formations.module,
        name="formations-module",
    ),
    path(
        "formations/modules/<str:module_id>/lecons/",
        formations.lecons,
        name="formations-lecons",
    ),
    path(
        "formations/modules/<str:module_id>/ordre/",
        formations.ordre_des_lecons,
        name="formations-ordre-des-lecons",
    ),
    path(
        "formations/lecons/<str:lecon_id>/",
        formations.lecon,
        name="formations-lecon",
    ),
    # Un achat : retirer l'acces qu'il donne, ou le retablir. Jamais de
    # suppression. AVANT le motif a parametre, comme `modules/` et `lecons/`.
    path(
        "formations/achats/<str:achat_id>/",
        formations.achat,
        name="formations-achat",
    ),
    # Les seances en presentiel et leur feuille d'emargement. AVANT le motif
    # a parametre, comme `modules/`, `lecons/` et `achats/`. Une seance
    # s'annule, une signature ne se retire pas : toujours aucun DELETE.
    path(
        "formations/seances/<str:seance_id>/",
        suivi_des_formations.seance,
        name="formations-seance",
    ),
    path(
        "formations/seances/<str:seance_id>/feuille/",
        suivi_des_formations.feuille,
        name="formations-seance-feuille",
    ),
    path(
        "formations/<str:formation_id>/",
        formations.formation,
        name="formations-formation",
    ),
    # Le suivi des eleves (Qualiopi) : le tableau, son export pour
    # l'auditeur, et les seances de la formation.
    path(
        "formations/<str:formation_id>/eleves/",
        suivi_des_formations.eleves,
        name="formations-eleves",
    ),
    path(
        "formations/<str:formation_id>/eleves.csv",
        suivi_des_formations.eleves_csv,
        name="formations-eleves-csv",
    ),
    path(
        "formations/<str:formation_id>/seances/",
        suivi_des_formations.seances,
        name="formations-seances",
    ),
    # Les achats d'une formation, retires compris.
    path(
        "formations/<str:formation_id>/achats/",
        formations.achats,
        name="formations-achats",
    ),
    path(
        "formations/<str:formation_id>/modules/",
        formations.modules,
        name="formations-modules",
    ),
    path(
        "formations/<str:formation_id>/ordre/",
        formations.ordre_des_modules,
        name="formations-ordre-des-modules",
    ),
    # Ce qui fabrique chaque livrable, en lecture seule.
    path(
        "supervision/livrables/",
        supervision.livrables,
        name="supervision-livrables",
    ),
    path(
        "supervision/abonnes/",
        actions.creer_abonne,
        name="supervision-creer-abonne",
    ),
    path(
        "supervision/organisations/<str:organisation_id>/doter/",
        actions.doter,
        name="supervision-doter",
    ),
    path(
        "supervision/organisations/<str:organisation_id>/marque-par-client/",
        actions.basculer_marque_par_client,
        name="supervision-marque-par-client",
    ),
    path(
        "supervision/organisations/<str:organisation_id>/statut/",
        actions.basculer_statut,
        name="supervision-statut",
    ),
    path(
        "supervision/organisations/<str:organisation_id>/resilier/",
        actions.resilier_abonnement,
        name="supervision-resilier",
    ),
    path(
        "supervision/demandes/<str:demande_id>/traiter/",
        actions.traiter_demande,
        name="supervision-traiter",
    ),
    # Système
    path("system/", views.system_status, name="system-status"),
    path("system/recherche/", views.system_recherche, name="system-recherche"),
    # Génération manuelle
    path("generate/", views.create_generation, name="generate"),
    # ── Prospection (espace admin) ──────────────────────────────────────────
    path("prospection/apercu/", prospection.apercu, name="prospection-apercu"),
    path("prospection/metriques/", prospection.metriques, name="prospection-metriques"),
    # La boîte de la prospection : réponses des prospects (01/12/2026).
    path("prospection/reponses/", prospection.reponses, name="prospection-reponses"),
    path(
        "prospection/boite/relever/",
        prospection.boite_relever, name="prospection-boite-relever",
    ),
    path(
        "prospection/reponses/<str:reponse_id>/proposer/",
        prospection.reponse_proposer, name="prospection-reponse-proposer",
    ),
    path(
        "prospection/reponses/<str:reponse_id>/traiter/",
        prospection.reponse_traiter, name="prospection-reponse-traiter",
    ),
    path(
        "prospection/reponses/<str:reponse_id>/rattacher/",
        prospection.reponse_rattacher, name="prospection-reponse-rattacher",
    ),
    path("prospection/assistant/", prospection.assistant, name="prospection-assistant"),
    path(
        "prospection/automatisation/",
        prospection.automatisation, name="prospection-automatisation",
    ),
    path(
        "prospection/conversations/",
        prospection.conversations, name="prospection-conversations",
    ),
    path(
        "prospection/conversations/<str:conversation_id>/",
        prospection.conversation_detail, name="prospection-conversation",
    ),
    path("prospection/campagnes/", prospection.campagnes, name="prospection-campagnes"),
    path(
        "prospection/campagnes/<str:campagne_id>/",
        prospection.campagne_detail, name="prospection-campagne",
    ),
    path(
        "prospection/campagnes/<str:campagne_id>/sequence/",
        prospection.campagne_sequence, name="prospection-campagne-sequence",
    ),
    path(
        "prospection/campagnes/<str:campagne_id>/rechercher/",
        prospection.campagne_rechercher, name="prospection-campagne-rechercher",
    ),
    path("prospection/prospects/", prospection.prospects, name="prospection-prospects"),
    path(
        "prospection/prospects/<str:prospect_id>/",
        prospection.prospect_detail, name="prospection-prospect",
    ),
    path(
        "prospection/prospects/<str:prospect_id>/desinscrire/",
        prospection.prospect_desinscrire, name="prospection-desinscrire",
    ),
    path(
        "prospection/prospects/<str:prospect_id>/statut/",
        prospection.prospect_statut, name="prospection-prospect-statut",
    ),
    path(
        "prospection/prospects/<str:prospect_id>/qualifier/",
        prospection.prospect_qualifier, name="prospection-prospect-qualifier",
    ),
    path(
        "prospection/prospects/<str:prospect_id>/rediger/",
        prospection.prospect_rediger, name="prospection-prospect-rediger",
    ),
    path("prospection/messages/", prospection.messages, name="prospection-messages"),
    path(
        "prospection/messages/valider-lot/",
        prospection.messages_valider_lot, name="prospection-messages-valider-lot",
    ),
    path(
        "prospection/messages/envoyer-lot/",
        prospection.messages_envoyer_lot, name="prospection-messages-envoyer-lot",
    ),
    path(
        "prospection/messages/<str:message_id>/",
        prospection.message_detail, name="prospection-message",
    ),
    path(
        "prospection/messages/<str:message_id>/valider/",
        prospection.message_valider, name="prospection-message-valider",
    ),
    path(
        "prospection/messages/<str:message_id>/envoyer/",
        prospection.message_envoyer, name="prospection-message-envoyer",
    ),
    path(
        "prospection/messages/<str:message_id>/annuler/",
        prospection.message_annuler, name="prospection-message-annuler",
    ),
    path(
        "prospection/messages/<str:message_id>/brouillon/",
        prospection.message_brouillon, name="prospection-message-brouillon",
    ),
    path(
        "prospection/messages/<str:message_id>/evenements/",
        prospection.message_evenements, name="prospection-message-evenements",
    ),
]
