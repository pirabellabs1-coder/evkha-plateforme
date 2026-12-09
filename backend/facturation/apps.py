from django.apps import AppConfig


class FacturationConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "facturation"
    verbose_name = "Facturation"

    def ready(self) -> None:
        from . import signaux  # noqa: F401 — branche la facture sur l'encaissement
