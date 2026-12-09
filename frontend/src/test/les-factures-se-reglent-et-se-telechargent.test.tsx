/** Les factures émises par la plateforme (demande du 07/12/2026).
 *
 * L'administration montre ce qui manque avant d'activer, la liste des
 * factures émises et les paiements restés sans facture ; l'espace client
 * montre les siennes. Les charges servies ont la forme que
 * `facturation.vues` écrit.
 */
import React from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { afterEach, describe, expect, it } from "vitest";

import { SectionFactures } from "../admin/pages/factures/Factures";
import { MesFactures } from "../espace/composants/MesFactures";
import { server } from "./server";

const ADMIN = `${window.location.origin}/api/dashboard/facturation`;
const ESPACE = `${window.location.origin}/api/espace/factures/`;

const FACTURE = {
  id: "f1",
  numero: "F-2026-00001",
  emise_le: "2026-12-09T10:00:00+00:00",
  client: "Boulangerie Durand",
  email: "client@exemple.fr",
  designation: "Crédits supplémentaires EVKHA × 3",
  total_ttc_cents: 17700,
  total_tva_cents: 2950,
  devise: "EUR",
  envoyee_le: "2026-12-09T10:00:05+00:00",
  erreur_envoi: "",
};

const REGLAGES = {
  raison_sociale: "EVKHA BUSINESS & FORMATIONS",
  forme_juridique: "Entrepreneur individuel (EI)",
  adresse: "41 rue Jacquemars Giélée\n59800 Lille",
  siret: "751 737 610 00020",
  rcs: "",
  numero_tva: "FR90751737610",
  email: "contact@evkha.fr",
  mentions: "",
  regime_etudes: "",
  regime_formations: "",
  active: false,
  active_le: null,
  manques: ["le régime de TVA des études et abonnements"],
  regimes: [
    { valeur: "tva_20", libelle: "TVA 20 %" },
    { valeur: "franchise", libelle: "Franchise en base" },
  ],
};

function monter(element: React.ReactElement) {
  const requetes = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={requetes}>{element}</QueryClientProvider>);
}

afterEach(() => cleanup());

describe("les factures", () => {
  it("l'administration dit ce qui manque avant d'activer, et liste factures et paiements à facturer", async () => {
    server.use(
      http.get(`${ADMIN}/reglages/`, () => HttpResponse.json(REGLAGES)),
      http.get(`${ADMIN}/factures/`, () =>
        HttpResponse.json({
          factures: [FACTURE],
          sans_facture: [
            { id: "e9", client: "Cabinet Martin", objet: "Abonnement", montant_cents: 4900, devise: "EUR", paye_le: "2026-12-01T09:00:00+00:00" },
          ],
          reglages_actifs: false,
        }),
      ),
    );
    monter(<SectionFactures />);

    expect(await screen.findByText(/À compléter avant d'activer : le régime de TVA/)).toBeTruthy();
    expect(await screen.findByText("F-2026-00001")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Télécharger la facture F-2026-00001" })).toBeTruthy();
    expect(screen.getByText("Cabinet Martin")).toBeTruthy();
    // Facturation inactive : le bouton ne peut rien émettre.
    expect((screen.getByRole("button", { name: "Facturer" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("l'espace client liste ses factures", async () => {
    server.use(http.get(ESPACE, () => HttpResponse.json({ factures: [FACTURE] })));
    monter(<MesFactures />);
    expect(await screen.findByText("F-2026-00001")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Télécharger la facture F-2026-00001" })).toBeTruthy();
  });

  it("l'espace client sans facture le dit", async () => {
    server.use(http.get(ESPACE, () => HttpResponse.json({ factures: [] })));
    monter(<MesFactures />);
    expect(await screen.findByText("Aucune facture pour l'instant.")).toBeTruthy();
  });
});
