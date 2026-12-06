// Connexion des Pages Facebook (et des comptes Instagram reliés) aux automatisations DM, comme « Connecter avec Facebook »
// chez ManyChat : un clic dans le Pilotage ouvre la fenêtre de connexion Meta, la personne choisit ses Pages, et c'est fait.
//
//  GET ?start=1&retour=<page du Pilotage>  → redirige vers la fenêtre de connexion Facebook (état signé)
//  GET ?code=…&state=…                     → retour de Facebook : échange du code, enregistrement des Pages, retour au Pilotage
//  POST { user_token }                     → même chose avec un jeton collé à la main (secours)
//  GET (sans paramètre)                    → { app_id, configure } pour l'interface
//
// Pour chaque Page : jeton de Page sans expiration (issu d'un jeton utilisateur longue durée), compte Instagram relié,
// abonnement de la Page aux webhooks de l'app (commentaires, messages). Aucun jeton n'est renvoyé.
// Secrets : META_APP_ID, META_APP_SECRET ; facultatifs : META_LOGIN_CONFIG_ID (Facebook Login for Business),
// DM_RETOUR (adresse autorisée pour le retour, par défaut l'app Streamlit du Pilotage).
import { createClient } from "npm:@supabase/supabase-js@2";

const env = (k: string, d = "") => Deno.env.get(k) ?? d;
const V = env("GRAPH_VERSION", "v23.0");
const GRAPH = `https://graph.facebook.com/${V}`;
const APP_ID = env("META_APP_ID");
const APP_SECRET = env("META_APP_SECRET");
const CONFIG_ID = env("META_LOGIN_CONFIG_ID");
const SELF = `${env("SUPABASE_URL")}/functions/v1/meta-connect`;
const RETOURS = env("DM_RETOUR", "https://flugia-pilotage.streamlit.app/").split(",").map((s) => s.trim()).filter(Boolean);
// Autorisations attendues (celles de la configuration « Connexion Pages DM » de l'app Meta).
const SCOPES = ["pages_show_list", "pages_manage_metadata", "pages_read_engagement", "pages_messaging",
  "instagram_basic", "instagram_manage_comments", "instagram_manage_messages", "business_management"];
const db = createClient(env("SUPABASE_URL"), env("SUPABASE_SERVICE_ROLE_KEY"), { auth: { persistSession: false } });
const json = (o: unknown, status = 200) => new Response(JSON.stringify(o), { status, headers: { "Content-Type": "application/json" } });
const redirect = (to: string) => new Response(null, { status: 302, headers: { Location: to, "Cache-Control": "no-store" } });

async function get(path: string, params: Record<string, string>) {
  const r = await fetch(`${GRAPH}${path}?${new URLSearchParams(params)}`);
  const j = await r.json().catch(() => ({}));
  if (!r.ok || j.error) throw new Error(j?.error?.message ?? `HTTP ${r.status}`);
  return j;
}

// État signé (HMAC avec la clé de l'app) : adresse de retour + heure, valable 1 heure.
const b64 = (s: string) => btoa(s).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
const unb64 = (s: string) => atob(s.replaceAll("-", "+").replaceAll("_", "/"));
async function hmac(data: string): Promise<string> {
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(APP_SECRET), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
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

// Enregistre les Pages accessibles avec ce jeton utilisateur et les abonne aux webhooks (non utilisées par défaut).
async function connect(userToken: string) {
  const long = await get("/oauth/access_token", { grant_type: "fb_exchange_token", client_id: APP_ID, client_secret: APP_SECRET, fb_exchange_token: userToken });
  const dbg = await get("/debug_token", { input_token: long.access_token, access_token: `${APP_ID}|${APP_SECRET}` });
  const perms = (dbg?.data?.scopes ?? []) as string[];
  const pages = await get("/me/accounts", { access_token: long.access_token, limit: "100", fields: "id,name,access_token,instagram_business_account{id,username}" });
  const out = [];
  for (const p of pages.data ?? []) {
    let statut = "ok";
    try {
      const r = await fetch(`${GRAPH}/${p.id}/subscribed_apps?${new URLSearchParams({ subscribed_fields: "feed,messages,messaging_postbacks", access_token: p.access_token })}`, { method: "POST" });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || j.error) statut = `abonnement refusé : ${j?.error?.message ?? r.status}`;
    } catch (e) { statut = `abonnement refusé : ${(e as Error).message}`; }
    const ig = p.instagram_business_account;
    // Nouvelle Page : non utilisée tant qu'elle n'est pas cochée dans le Pilotage ; une Page déjà connue garde son choix.
    const { data: old } = await db.from("ui_dm_comptes").select("actif").eq("id", p.id).limit(1);
    await db.from("ui_dm_comptes").upsert({
      id: p.id, nom: p.name, page_id: p.id, ig_id: ig?.id ?? null, ig_username: ig?.username ?? null, page_token: p.access_token,
      statut, actif: old?.[0]?.actif ?? 0, connecte_le: new Date().toISOString().slice(0, 19) + "+00:00",
    });
    out.push({ id: p.id, nom: p.name, instagram: ig?.username ?? null, statut });
  }
  return { pages: out, permissions_manquantes: SCOPES.filter((x) => !perms.includes(x)) };
}

Deno.serve(async (req) => {
  const url = new URL(req.url);
  const q = (k: string) => url.searchParams.get(k) ?? "";
  if (!APP_ID || !APP_SECRET) {
    return req.method === "GET" && !q("start") && !q("code")
      ? json({ app_id: APP_ID || null, configure: false })
      : json({ error: "Secrets META_APP_ID et META_APP_SECRET manquants dans Supabase." }, 500);
  }
  if (req.method === "GET" && q("start")) { // 1. départ vers la fenêtre de connexion Facebook
    const retour = q("retour") || RETOURS[0];
    if (!allowed(retour)) return json({ error: "Adresse de retour non autorisée." }, 400);
    const p: Record<string, string> = { client_id: APP_ID, redirect_uri: SELF, state: await makeState(retour), response_type: "code" };
    if (CONFIG_ID) p.config_id = CONFIG_ID; else p.scope = SCOPES.join(",");
    return redirect(`https://www.facebook.com/${V}/dialog/oauth?${new URLSearchParams(p)}`);
  }
  if (req.method === "GET" && (q("code") || q("error"))) { // 2. retour de Facebook
    const retour = await readState(q("state"));
    if (!retour || !allowed(retour)) {
      return back(`${RETOURS[0].replace(/\/$/, "")}/automatisations-comptes`,
        { connexion: "erreur", detail: "Lien de connexion expiré : cliquez à nouveau sur « Se connecter avec Facebook »." });
    }
    if (q("error")) return back(retour, { connexion: "annulee" });
    try {
      const tok = await get("/oauth/access_token", { client_id: APP_ID, client_secret: APP_SECRET, redirect_uri: SELF, code: q("code") });
      const res = await connect(tok.access_token);
      return back(retour, { connexion: "ok", pages: String(res.pages.length), manque: res.permissions_manquantes.join(",") });
    } catch (e) {
      return back(retour, { connexion: "erreur", detail: (e as Error).message.slice(0, 200) });
    }
  }
  if (req.method === "GET") return json({ app_id: APP_ID, configure: true, redirect_uri: SELF });
  if (req.method !== "POST") return json({ error: "Méthode non prise en charge." }, 405);
  const { user_token } = await req.json().catch(() => ({}));
  if (!user_token) return json({ error: "Jeton manquant." }, 400);
  try {
    const dbg = await get("/debug_token", { input_token: user_token, access_token: `${APP_ID}|${APP_SECRET}` });
    if (!dbg?.data?.is_valid || String(dbg.data.app_id) !== APP_ID) return json({ error: "Ce jeton n'a pas été généré pour l'app Meta des automatisations." }, 403);
    return json(await connect(user_token));
  } catch (e) {
    return json({ error: (e as Error).message }, 400);
  }
});
