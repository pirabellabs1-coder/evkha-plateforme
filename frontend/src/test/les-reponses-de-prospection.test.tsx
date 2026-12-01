/** L'onglet « Réponses » de la prospection (01/12/2026) : lire la réponse
 * d'un prospect, demander la suite à l'agent APRÈS confirmation, et dire
 * quand la boîte n'est pas branchée. `React` est importé nommément : `src/test`
 * est hors du `tsconfig`. */
import React from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";

import { VueReponses } from "../admin/pages/prospection/Reponses";
import { server } from "./server";

const RACINE = `${window.location.origin}/api/dashboard/prospection`;

const REPONSE = {
  id: "r1",
  expediteur: "marie@alpha.fr",
  nom_expediteur: "Marie",
  objet: "Re: Votre business plan",
  texte: "Oui, appelez-moi jeudi.",
  recue_le: "2026-12-01T10:00:00Z",
  automatique: false,
  authentifiee: true,
  prospect_id: "p1",
  prospect_nom: "Alpha",
  prospect_statut: "a_repondu",
  message_objet: "Votre business plan",
  categorie: "",
  categorie_libelle: "",
  resume: "",
  analysee_le: null,
  traitee_le: null,
  suites: [],
};

const BOITE = {
  configuree: true,
  adresse: "prospection@evkha.fr",
  dernier_releve: { le: "2026-12-01T10:05:00Z", erreur: "" },
};

function rendre(allerValider = () => undefined) {
  localStorage.setItem("evkha_token", "jeton-d-administration");
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <VueReponses allerValider={allerValider} />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("l'onglet Réponses", () => {
  it("montre la réponse, son prospect et la boîte relevée", async () => {
    server.use(
      http.get(`${RACINE}/reponses/`, () =>
        HttpResponse.json({ reponses: [REPONSE], a_traiter: 1, boite: BOITE }),
      ),
    );
    rendre();
    expect(await screen.findByText("Oui, appelez-moi jeudi.")).toBeInTheDocument();
    expect(screen.getByText("Alpha")).toBeInTheDocument();
    expect(screen.getByText(/Boîte prospection@evkha.fr/)).toBeInTheDocument();
  });

  it("ne demande la suite à l'agent qu'après confirmation", async () => {
    let appels = 0;
    let corps: unknown = null;
    server.use(
      http.get(`${RACINE}/reponses/`, () =>
        HttpResponse.json({ reponses: [REPONSE], a_traiter: 1, boite: BOITE }),
      ),
      http.post(`${RACINE}/reponses/r1/proposer/`, async ({ request }) => {
        appels += 1;
        corps = await request.json();
        return HttpResponse.json({
          ...REPONSE,
          categorie: "interesse",
          categorie_libelle: "Intéressé",
          resume: "Veut un appel.",
          analysee_le: "2026-12-01T10:06:00Z",
          suites: [{ id: "m9", objet: "Re: Votre business plan", statut: "brouillon" }],
        });
      }),
    );
    const confirmer = vi.spyOn(window, "confirm").mockReturnValue(false);
    rendre();
    fireEvent.click(await screen.findByRole("button", { name: "Proposer la suite" }));
    expect(confirmer).toHaveBeenCalledWith(expect.stringContaining("facturé"));
    expect(appels).toBe(0);

    confirmer.mockReturnValue(true);
    fireEvent.click(screen.getByRole("button", { name: "Proposer la suite" }));
    expect(await screen.findByText(/validez-la dans « À valider »/)).toBeInTheDocument();
    expect(appels).toBe(1);
    expect(corps).toEqual({ confirmer: true });
  });

  it("dit comment brancher la boîte quand elle ne l'est pas", async () => {
    server.use(
      http.get(`${RACINE}/reponses/`, () =>
        HttpResponse.json({
          reponses: [],
          a_traiter: 0,
          boite: { configuree: false, adresse: "", dernier_releve: {} },
        }),
      ),
    );
    rendre();
    expect(await screen.findByText(/n'est pas encore branchée/)).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Relever maintenant" })).toBeDisabled(),
    );
  });
});
