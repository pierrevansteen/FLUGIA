// Connexion des pages entreprise LinkedIn aux automatisations (« Se connecter avec LinkedIn » dans le Pilotage).
//
//  GET ?start=1&retour=<page du Pilotage>  → fenêtre d'autorisation LinkedIn (état signé)
//  GET ?code=…&state=…                     → retour de LinkedIn : jeton, pages dont la personne est administratrice, retour au Pilotage
//  GET (sans paramètre)                    → { configure } pour l'interface
//
// Chaque page est enregistrée dans ui_dm_comptes (reseau = linkedin), décochée par défaut. Le jeton LinkedIn dure 60 jours :
// le relevé (fonction linkedin-poll) le renouvelle s'il dispose d'un jeton de renouvellement, sinon il faut se reconnecter.
// Accès requis sur l'app LinkedIn : produit « Community Management API » (r_organization_social, w_organization_social,
// rw_organization_admin). Secrets : LINKEDIN_CLIENT_ID, LINKEDIN_CLIENT_SECRET ; facultatif : LINKEDIN_VERSION (AAAAMM).
import { createClient } from "npm:@supabase/supabase-js@2";

const env = (k: string, d = "") => Deno.env.get(k) ?? d;
const CLIENT_ID = env("LINKEDIN_CLIENT_ID");
const CLIENT_SECRET = env("LINKEDIN_CLIENT_SECRET");
const SECRET = CLIENT_SECRET || env("SUPABASE_SERVICE_ROLE_KEY");
const SELF = `${env("SUPABASE_URL")}/functions/v1/linkedin-connect`;
const RETOURS = env("DM_RETOUR", "https://flugia-pilotage.streamlit.app/").split(",").map((s) => s.trim()).filter(Boolean);
const SCOPES = ["r_organization_social", "w_organization_social", "rw_organization_admin"];
const db = createClient(env("SUPABASE_URL"), env("SUPABASE_SERVICE_ROLE_KEY"), { auth: { persistSession: false } });
const json = (o: unknown, status = 200) => new Response(JSON.stringify(o), { status, headers: { "Content-Type": "application/json" } });
const redirect = (to: string) => new Response(null, { status: 302, headers: { Location: to, "Cache-Control": "no-store" } });

// LinkedIn retire ses versions d'API après environ un an : par défaut, celle d'il y a deux mois.
function version(): string {
  if (env("LINKEDIN_VERSION")) return env("LINKEDIN_VERSION");
  const d = new Date();
  d.setUTCMonth(d.getUTCMonth() - 2);
  return `${d.getUTCFullYear()}${String(d.getUTCMonth() + 1).padStart(2, "0")}`;
}
const headers = (token: string) => ({ Authorization: `Bearer ${token}`, "LinkedIn-Version": version(), "X-Restli-Protocol-Version": "2.0.0" });

// État signé : adresse de retour + heure, valable 1 heure.
const b64 = (s: string) => btoa(s).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
const unb64 = (s: string) => atob(s.replaceAll("-", "+").replaceAll("_", "/"));
async function hmac(data: string): Promise<string> {
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(SECRET), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = new Uint8Array(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(data)));
  return [...sig].map((b) => b.toString(16).padStart(2, "0")).join("");
}
async function makeState(retour: string) {
  const body = b64(JSON.stringify({ r: retour, t: Date.now(), n: crypto.randomUUID() }));
  return `${body}.${await hmac(body)}`;
}
async function readState(state: string): Promise<string | null> {
  const [body, sig] = (state || "").split(".");
  if (!body || !sig || sig !== (await hmac(body))) return null;
  const o = JSON.parse(unb64(body));
  return Date.now() - o.t < 60 * 60_000 ? o.r : null;
}
const allowed = (u: string) => RETOURS.some((r) => u.startsWith(r));
const back = (retour: string, params: Record<string, string>) => {
  const u = new URL(retour);
  for (const [k, v] of Object.entries(params)) u.searchParams.set(k, v);
  return redirect(u.toString());
};

async function li(path: string, token: string) {
  const r = await fetch(`https://api.linkedin.com/rest${path}`, { headers: headers(token) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j?.message ?? `LinkedIn HTTP ${r.status}`);
  return j;
}

async function connect(code: string) {
  const r = await fetch("https://www.linkedin.com/oauth/v2/accessToken", {
    method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ grant_type: "authorization_code", code, redirect_uri: SELF, client_id: CLIENT_ID, client_secret: CLIENT_SECRET }),
  });
  const tok = await r.json().catch(() => ({}));
  if (!r.ok || !tok.access_token) throw new Error(tok.error_description ?? "Jeton LinkedIn refusé.");
  const expire = new Date(Date.now() + Number(tok.expires_in ?? 5184000) * 1000).toISOString().slice(0, 19) + "+00:00";
  // Pages dont la personne est administratrice
  const acl = await li("/organizationAcls?q=roleAssignee&role=ADMINISTRATOR&state=APPROVED&count=100", tok.access_token);
  const out = [];
  for (const e of acl.elements ?? []) {
    const urn: string = e.organization ?? e.organizationTarget;
    const id = urn?.split(":").pop();
    if (!id) continue;
    let nom = `Page ${id}`;
    try { nom = (await li(`/organizations/${id}`, tok.access_token)).localizedName ?? nom; } catch (_e) { /* nom par défaut */ }
    const cid = `li:${id}`;
    const { data: old } = await db.from("ui_dm_comptes").select("actif").eq("id", cid).limit(1);
    await db.from("ui_dm_comptes").upsert({
      id: cid, reseau: "linkedin", nom, org_urn: urn, page_token: tok.access_token, refresh_token: tok.refresh_token ?? null,
      token_expire: expire, statut: "ok", actif: old?.[0]?.actif ?? 0, connecte_le: new Date().toISOString().slice(0, 19) + "+00:00",
    });
    out.push({ id: cid, nom });
  }
  return out;
}

Deno.serve(async (req) => {
  const url = new URL(req.url);
  const q = (k: string) => url.searchParams.get(k) ?? "";
  if (!CLIENT_ID || !CLIENT_SECRET) {
    return !q("start") && !q("code") ? json({ configure: false })
      : json({ error: "Secrets LINKEDIN_CLIENT_ID et LINKEDIN_CLIENT_SECRET manquants dans Supabase." }, 500);
  }
  if (q("start")) {
    const retour = q("retour") || RETOURS[0];
    if (!allowed(retour)) return json({ error: "Adresse de retour non autorisée." }, 400);
    return redirect(`https://www.linkedin.com/oauth/v2/authorization?${new URLSearchParams({
      response_type: "code", client_id: CLIENT_ID, redirect_uri: SELF, state: await makeState(retour), scope: SCOPES.join(" "),
    })}`);
  }
  if (q("code") || q("error")) {
    const retour = await readState(q("state"));
    if (!retour || !allowed(retour)) {
      return back(`${RETOURS[0].replace(/\/$/, "")}/automatisations-comptes`,
        { li_connexion: "erreur", detail: "Lien de connexion expiré : cliquez à nouveau sur « Se connecter avec LinkedIn »." });
    }
    if (q("error") === "invalid_scope_error") {
      return back(retour, { li_connexion: "erreur", detail: "LinkedIn n'a pas encore accordé l'accès « Community Management » à l'app " +
        "(demande en cours d'examen). La connexion fonctionnera dès que LinkedIn aura validé la demande." });
    }
    if (q("error")) return back(retour, { li_connexion: "annulee", detail: q("error_description").slice(0, 200) });
    try {
      const pages = await connect(q("code"));
      return back(retour, { li_connexion: "ok", pages: String(pages.length) });
    } catch (e) {
      return back(retour, { li_connexion: "erreur", detail: (e as Error).message.slice(0, 200) });
    }
  }
  return json({ configure: true, redirect_uri: SELF });
});
