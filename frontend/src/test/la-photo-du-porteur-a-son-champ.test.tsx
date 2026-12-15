/** Business plan : la photo du porteur se dépose dans un champ à elle.
 *
 * Demande du gérant, 15/12/2026 : « lorsque la personne ajoute sa photo dans la
 * pièce jointe, ça ne passe pas. Il faut un champ qui va permettre à la
 * personne d'uploader directement sa photo. »
 *
 * Le champ dépose sous la catégorie `photo`, et l'identifiant rendu part AVEC
 * la commande : c'est lui que le serveur rattache au dossier.
 *
 * `React` est importé nommément : `src/test` est hors du `tsconfig`.
 */
import React from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { espaceApi, jeton } from "../espace/api";
import { server } from "./server";

vi.mock("@tanstack/react-router", () => ({
  useNavigate: () => () => undefined,
  useRouterState: () => "",
  Link: ({ children }: { children: React.ReactNode }) => <a href="#">{children}</a>,
}));

const { Commander } = await import("../espace/pages/Commander");

const ESPACE = `${window.location.origin}/api/espace`;

const MOI = {
  acces_ouvert: true,
  assistance: false,
  utilisateur: {
    email: "eva@exemple.fr", prenom: "Eva", nom: "", role: "proprietaire",
    droits: ["commander", "consulter_livrables"],
  },
  organisation: {
    id: "org-1", raison_sociale: "Cabinet Eva", statut: "active",
    marque_blanche: true, validation_socle_par_client: false,
    type_de_compte: "abonne",
    acces_assistance: { accorde: false, accorde_le: "", accorde_par: "" },
  },
  credits: { solde: 3, seuil_alerte: 1, alerte: false },
  abonnement: null,
  souscription_en_attente: null,
};

function document_(type: string, libelle: string) {
  return { type, libelle, description: "", cout_credits: 1, questions: 1, couvert: true };
}

function questionnaire(type: string) {
  return {
    type, titre: "Questionnaire", note: "",
    sections: [{
      titre: "Votre projet", introduction: "",
      champs: [{
        identifiant: "PROJET", libelle: "Nom du projet", obligatoire: true,
        type: "texte", aide: "", exemple: "",
      }],
    }],
  };
}

let commandes: Record<string, unknown>[] = [];

function espaceEnMarche() {
  server.use(
    http.get(`${ESPACE}/moi/`, () => HttpResponse.json(MOI)),
    http.get(`${ESPACE}/catalogue/`, () =>
      HttpResponse.json({
        solde: 3, peut_commander: true,
        documents: [
          document_("business_plan", "Business plan"),
          document_("market_study", "Étude de marché"),
        ],
      }),
    ),
    http.get(`${ESPACE}/formulaire/:type/`, ({ params }) =>
      HttpResponse.json(questionnaire(String(params.type))),
    ),
    http.get(`${ESPACE}/fichiers/`, () => HttpResponse.json({ pieces: [] })),
    http.post(`${ESPACE}/fichiers/`, () => {
      return HttpResponse.json(
        {
          id: "photo-1", categorie: "photo", nom: "moi.jpg", taille_octets: 10,
          type_mime: "image/jpeg", date: "2026-12-15T10:00:00Z", url: "",
        },
        { status: 201 },
      );
    }),
    http.post(`${ESPACE}/commander/`, async ({ request }) => {
      commandes.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json(
        { job_id: "j-1", statut: "pending", cout_credits: 1 }, { status: 202 },
      );
    }),
  );
}

function rendre(livrable: string) {
  window.history.pushState({}, "", `/espace/commander?livrable=${livrable}`);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <Commander />
    </QueryClientProvider>,
  );
}

async function lancer() {
  const bouton = await screen.findByRole("button", { name: /Lancer la génération/ });
  await waitFor(() => expect(bouton).toBeEnabled());
  fireEvent.change(screen.getByLabelText(/Nom du projet/), { target: { value: "Forge" } });
  fireEvent.click(bouton);
  await waitFor(() => expect(commandes).toHaveLength(1));
}

describe("la photo du porteur a son champ", () => {
  beforeEach(() => {
    localStorage.clear();
    jeton.ecrire("jeton-de-session");
    commandes = [];
    Element.prototype.scrollIntoView = vi.fn();
    espaceEnMarche();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
  });

  it("le business plan propose le champ, dépose en « photo » et joint l'identifiant à la commande", async () => {
    // Le dépôt réel est observé à son appel : jsdom n'envoie pas un corps
    // multipart que le simulateur sache relire.
    const depot = vi.spyOn(espaceApi, "deposerFichier");
    const { container } = rendre("business_plan");
    await screen.findByRole("heading", { name: "Photo du porteur de projet" });

    const champ = container.querySelector<HTMLInputElement>(
      'input[type="file"][accept*="image/webp"]',
    );
    expect(champ).not.toBeNull();
    fireEvent.change(champ!, {
      target: { files: [new File(["x"], "moi.jpg", { type: "image/jpeg" })] },
    });

    await screen.findByText(/Photo retenue pour ce business plan : moi\.jpg/);
    expect(depot).toHaveBeenCalledTimes(1);
    expect(depot.mock.calls[0]?.[1]).toBe("photo");

    await lancer();
    expect(commandes[0]?.photo).toBe("photo-1");
  });

  it("contre-épreuve : sans photo déposée, la commande part sans photo", async () => {
    rendre("business_plan");
    await screen.findByRole("heading", { name: "Photo du porteur de projet" });

    await lancer();

    expect(commandes[0]).not.toHaveProperty("photo");
  });

  it("contre-épreuve : une étude de marché ne propose pas le champ", async () => {
    rendre("market_study");
    await screen.findByRole("button", { name: /Lancer la génération/ });

    expect(
      screen.queryByRole("heading", { name: "Photo du porteur de projet" }),
    ).toBeNull();
  });
});
